from datetime import datetime, timedelta
from typing import Optional, Tuple
from jose import JWTError, jwt
from passlib.context import CryptContext
import uuid
import secrets
import hashlib

from app.config import get_settings

settings = get_settings()
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# Hardware device tokens: long-lived, revocable, not bound to JWT token_version.
DEVICE_TOKEN_PREFIX = "saiyia_d_"


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)


def get_password_hash(password: str) -> str:
    return pwd_context.hash(password)


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(days=settings.access_token_expire_days)
    to_encode.update({
        "exp": expire,
        "iat": datetime.utcnow(),
        "jti": uuid.uuid4().hex,
    })
    return jwt.encode(to_encode, settings.secret_key, algorithm="HS256")


def decode_token(token: str) -> Optional[dict]:
    try:
        return jwt.decode(token, settings.secret_key, algorithms=["HS256"])
    except JWTError:
        return None


def is_device_token(token: str) -> bool:
    return bool(token) and token.startswith(DEVICE_TOKEN_PREFIX)


def hash_device_token(token: str) -> str:
    """SHA-256 hex digest — fast enough for every API request (unlike bcrypt)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_device_token() -> Tuple[str, str, str]:
    """Returns (plaintext_token, token_hash, token_hint).

    Plaintext is shown once to the caller; only hash+hint are stored.
    """
    secret = secrets.token_urlsafe(32)
    token = f"{DEVICE_TOKEN_PREFIX}{secret}"
    hint = secret[:12]
    return token, hash_device_token(token), hint
