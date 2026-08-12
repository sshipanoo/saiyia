from fastapi import APIRouter, Depends, HTTPException, status, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from pydantic import BaseModel, EmailStr, field_validator
from datetime import datetime, timedelta
import re

from app.database import get_db, User, Device
from app.security import (
    get_password_hash,
    verify_password,
    create_access_token,
    decode_token,
    is_device_token,
    hash_device_token,
    generate_device_token,
)
from app.ratelimit import limiter
from app.config import get_settings
from app.usage import get_or_create_usage, usage_snapshot

router = APIRouter()
security = HTTPBearer(auto_error=False)
settings = get_settings()

# Pre-generated dummy hash: run a verify() even when the user doesn't exist during
# login, so response timing doesn't leak whether the account exists (anti-enumeration)
_DUMMY_HASH = get_password_hash("timing_attack_mitigation_dummy_value")


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str
    display_name: str = ""

    @field_validator("password")
    @classmethod
    def _validate_password(cls, v: str) -> str:
        if len(v) < 10:
            raise ValueError("Password must be at least 10 characters")
        if len(v) > 128:
            raise ValueError("Password too long (128 characters max)")
        if not any(c.isalpha() for c in v):
            raise ValueError("Password must contain a letter")
        if not any(c.isdigit() for c in v):
            raise ValueError("Password must contain a digit")
        return v

    @field_validator("display_name")
    @classmethod
    def _limit_display_name(cls, v: str) -> str:
        v = (v or "").strip()[:50]
        return re.sub(r"[<>&\"']", "", v)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: dict


class UserResponse(BaseModel):
    id: int
    email: str
    display_name: str | None


def user_payload(user: User) -> dict:
    return {"id": user.id, "email": user.email, "display_name": user.display_name}


async def _user_from_jwt(token: str, db: AsyncSession) -> User | None:
    payload = decode_token(token)
    if not payload:
        return None
    user_id = payload.get("sub")
    try:
        uid = int(user_id)
    except (ValueError, TypeError):
        return None

    result = await db.execute(select(User).where(User.id == uid))
    user = result.scalar_one_or_none()
    if not user or not user.is_active:
        return None
    if payload.get("tv", 0) != user.token_version:
        return None
    return user


# Hardware may poll chat/TTS/ASR many times per minute — only touch last_used_at
# at most once per window so auth does not write the devices table every request.
_DEVICE_LAST_USED_MIN_INTERVAL = timedelta(minutes=5)


async def _user_from_device_token(token: str, db: AsyncSession) -> User | None:
    th = hash_device_token(token)
    result = await db.execute(
        select(Device).where(Device.token_hash == th, Device.is_active.is_(True))
    )
    device = result.scalar_one_or_none()
    if not device:
        return None

    result = await db.execute(select(User).where(User.id == device.user_id))
    user = result.scalar_one_or_none()
    if not user or not user.is_active:
        return None

    now = datetime.utcnow()
    if device.last_used_at is None or (now - device.last_used_at) >= _DEVICE_LAST_USED_MIN_INTERVAL:
        device.last_used_at = now
        await db.commit()
    return user


async def resolve_bearer_user(token: str, db: AsyncSession) -> User | None:
    """Shared by HTTP Depends and WebSocket auth."""
    if not token:
        return None
    if is_device_token(token):
        return await _user_from_device_token(token, db)
    return await _user_from_jwt(token, db)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Accepts either a user JWT or a hardware device token (saiyia_d_...)."""
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authorization header",
        )

    user = await resolve_bearer_user(credentials.credentials, db)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )
    return user


async def get_current_user_jwt_only(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Management endpoints (create device, change password) require a user JWT,
    not a device token — so a stolen device key cannot mint more devices."""
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authorization header",
        )
    if is_device_token(credentials.credentials):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Device tokens cannot access account management endpoints; use a user JWT",
        )
    user = await _user_from_jwt(credentials.credentials, db)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )
    return user


@router.post("/register", response_model=TokenResponse)
@limiter.limit("5/minute")
async def register(request: Request, req: RegisterRequest, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(User).where(User.email == req.email))
    if result.scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Email already registered")

    user = User(
        email=req.email,
        hashed_password=get_password_hash(req.password),
        display_name=req.display_name or req.email.split("@")[0],
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)

    token = create_access_token({"sub": str(user.id), "tv": user.token_version})
    return TokenResponse(access_token=token, user=user_payload(user))


@router.post("/login", response_model=TokenResponse)
@limiter.limit("5/minute")
async def login(request: Request, req: LoginRequest, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(User).where(User.email == req.email))
    user = result.scalar_one_or_none()

    if not user or not user.hashed_password:
        verify_password(req.password, _DUMMY_HASH)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")

    if not verify_password(req.password, user.hashed_password):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")

    token = create_access_token({"sub": str(user.id), "tv": user.token_version})
    return TokenResponse(access_token=token, user=user_payload(user))


@router.get("/me", response_model=UserResponse)
async def get_me(current_user: User = Depends(get_current_user)):
    return UserResponse(id=current_user.id, email=current_user.email, display_name=current_user.display_name)


@router.post("/logout")
async def logout(
    current_user: User = Depends(get_current_user_jwt_only),
    db: AsyncSession = Depends(get_db),
):
    """Log out everywhere for JWT sessions: bump token_version.
    Device tokens are NOT revoked — revoke them via DELETE /auth/devices/{id}."""
    current_user.token_version += 1
    await db.commit()
    return {"status": "logged out", "note": "Device tokens remain valid until explicitly revoked"}


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def _validate_new_password(cls, v: str) -> str:
        if len(v) < 10:
            raise ValueError("Password must be at least 10 characters")
        if len(v) > 128:
            raise ValueError("Password too long (128 characters max)")
        if not any(c.isalpha() for c in v):
            raise ValueError("Password must contain a letter")
        if not any(c.isdigit() for c in v):
            raise ValueError("Password must contain a digit")
        return v


@router.post("/change-password", response_model=TokenResponse)
async def change_password(
    req: ChangePasswordRequest,
    current_user: User = Depends(get_current_user_jwt_only),
    db: AsyncSession = Depends(get_db),
):
    """Change password and bump token_version (revokes all old JWTs).
    Returns a fresh access token. Device tokens are unaffected."""
    if not current_user.hashed_password or not verify_password(req.old_password, current_user.hashed_password):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Old password is incorrect")
    current_user.hashed_password = get_password_hash(req.new_password)
    current_user.token_version += 1
    await db.commit()
    await db.refresh(current_user)
    token = create_access_token({"sub": str(current_user.id), "tv": current_user.token_version})
    return TokenResponse(access_token=token, user=user_payload(current_user))


class DeleteAccountRequest(BaseModel):
    password: str


@router.post("/delete-account")
@limiter.limit("5/minute")
async def delete_account(
    request: Request,
    req: DeleteAccountRequest,
    current_user: User = Depends(get_current_user_jwt_only),
    db: AsyncSession = Depends(get_db),
):
    """Delete the account (cascade: devices + usage rows)."""
    if not current_user.hashed_password or not verify_password(req.password, current_user.hashed_password):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Incorrect password")
    await db.delete(current_user)
    await db.commit()
    return {"status": "account deleted"}


# --- Device tokens (hardware) -------------------------------------------------

class CreateDeviceRequest(BaseModel):
    name: str = "device"

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = (v or "device").strip()[:100]
        v = re.sub(r"[<>&\"']", "", v)
        return v or "device"


class DeviceResponse(BaseModel):
    id: int
    name: str
    token_hint: str
    is_active: bool
    last_used_at: datetime | None
    created_at: datetime | None


class CreateDeviceResponse(BaseModel):
    id: int
    name: str
    token: str
    token_hint: str
    warning: str = (
        "Store this token on the device now. It will not be shown again. "
        "Use Authorization: Bearer <token> like a JWT."
    )


@router.post("/devices", response_model=CreateDeviceResponse)
@limiter.limit("10/minute")
async def create_device(
    request: Request,
    req: CreateDeviceRequest,
    current_user: User = Depends(get_current_user_jwt_only),
    db: AsyncSession = Depends(get_db),
):
    """Create a long-lived device token for hardware. Requires user JWT.

    Token format: saiyia_d_<secret> — embed on ESP32/etc., never commit to git.
    """
    count = await db.scalar(
        select(func.count()).select_from(Device).where(
            Device.user_id == current_user.id,
            Device.is_active.is_(True),
        )
    )
    if count is not None and count >= settings.max_devices_per_user:
        raise HTTPException(
            status_code=400,
            detail=f"Device limit reached ({settings.max_devices_per_user}). Revoke an old device first.",
        )

    plaintext, token_hash, hint = generate_device_token()
    device = Device(
        user_id=current_user.id,
        name=req.name,
        token_hash=token_hash,
        token_hint=hint,
        is_active=True,
    )
    db.add(device)
    await db.commit()
    await db.refresh(device)
    return CreateDeviceResponse(
        id=device.id,
        name=device.name,
        token=plaintext,
        token_hint=hint,
    )


@router.get("/devices", response_model=list[DeviceResponse])
async def list_devices(
    current_user: User = Depends(get_current_user_jwt_only),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Device)
        .where(Device.user_id == current_user.id)
        .order_by(Device.id.desc())
    )
    devices = result.scalars().all()
    return [
        DeviceResponse(
            id=d.id,
            name=d.name,
            token_hint=d.token_hint,
            is_active=d.is_active,
            last_used_at=d.last_used_at,
            created_at=d.created_at,
        )
        for d in devices
    ]


@router.delete("/devices/{device_id}")
async def revoke_device(
    device_id: int,
    current_user: User = Depends(get_current_user_jwt_only),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Device).where(Device.id == device_id, Device.user_id == current_user.id)
    )
    device = result.scalar_one_or_none()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    device.is_active = False
    await db.commit()
    return {"status": "revoked", "id": device_id}


class RenameDeviceRequest(BaseModel):
    name: str

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = (v or "").strip()[:100]
        v = re.sub(r"[<>&\"']", "", v)
        if not v:
            raise ValueError("Device name must not be empty")
        return v


@router.patch("/devices/{device_id}", response_model=DeviceResponse)
async def rename_device(
    device_id: int,
    req: RenameDeviceRequest,
    current_user: User = Depends(get_current_user_jwt_only),
    db: AsyncSession = Depends(get_db),
):
    """Rename a device without rotating its token. Requires user JWT."""
    result = await db.execute(
        select(Device).where(Device.id == device_id, Device.user_id == current_user.id)
    )
    device = result.scalar_one_or_none()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    device.name = req.name
    await db.commit()
    await db.refresh(device)
    return DeviceResponse(
        id=device.id,
        name=device.name,
        token_hint=device.token_hint,
        is_active=device.is_active,
        last_used_at=device.last_used_at,
        created_at=device.created_at,
    )


# --- Usage / quotas ----------------------------------------------------------

@router.get("/usage")
async def get_usage(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Today's usage counters and configured daily limits (UTC day)."""
    row = await get_or_create_usage(db, current_user.id)
    return usage_snapshot(row, settings)
