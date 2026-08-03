from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import declarative_base
from sqlalchemy import (
    Column, Integer, String, DateTime, Boolean, text, Date, BigInteger,
    ForeignKey, UniqueConstraint, Index,
)
from datetime import datetime, date

from app.config import get_settings

settings = get_settings()

engine = create_async_engine(
    settings.database_url,
    echo=settings.debug,
    pool_size=20,
    max_overflow=0,
)

AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)

Base = declarative_base()


class User(Base):
    """Minimal account model: no subscription/payment fields at all — this is
    an open-source voice gateway, whether and how to charge is up to whoever
    deploys it, not something this repo bakes in.

    Hardware should use Device tokens (see Device), not long-lived user passwords.
    """
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), unique=True, index=True, nullable=False)
    hashed_password = Column(String(255), nullable=True)
    display_name = Column(String(100), nullable=True)
    is_active = Column(Boolean, default=True)
    # Token version: incremented on logout/password change, instantly invalidating
    # every JWT issued to this user before that point (JWT revocation mechanism).
    # Device tokens are NOT tied to token_version — revoke them via /auth/devices.
    token_version = Column(Integer, nullable=False, default=0, server_default="0")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class Device(Base):
    """Long-lived credential for hardware / embedded clients.

    Plaintext token is shown once at creation (prefix saiyia_d_...), only a
    SHA-256 hash is stored. Prefer this over embedding user email/password on device.
    """
    __tablename__ = "devices"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(100), nullable=False, default="device")
    # sha256 hex of the full token — unique lookup key
    token_hash = Column(String(64), unique=True, nullable=False, index=True)
    # first 12 chars after prefix, for human display only (not sufficient to auth)
    token_hint = Column(String(16), nullable=False, default="")
    is_active = Column(Boolean, nullable=False, default=True, server_default="true")
    last_used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class UsageDaily(Base):
    """Per-user daily counters for soft cost control (not a billing system)."""
    __tablename__ = "usage_daily"
    __table_args__ = (
        UniqueConstraint("user_id", "day", name="uq_usage_daily_user_day"),
        Index("ix_usage_daily_user_day", "user_id", "day"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    day = Column(Date, nullable=False, default=date.today)
    chat_requests = Column(Integer, nullable=False, default=0, server_default="0")
    tts_chars = Column(Integer, nullable=False, default=0, server_default="0")
    asr_requests = Column(Integer, nullable=False, default=0, server_default="0")
    asr_bytes = Column(BigInteger, nullable=False, default=0, server_default="0")
    asr_stream_sessions = Column(Integer, nullable=False, default=0, server_default="0")
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


async def get_db():
    async with AsyncSessionLocal() as session:
        try:
            yield session
        finally:
            await session.close()


async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # Lightweight migrations for older deployments
        await conn.execute(
            text("ALTER TABLE users ADD COLUMN IF NOT EXISTS token_version INTEGER NOT NULL DEFAULT 0")
        )
