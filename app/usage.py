"""Per-user daily usage quotas.

This is a cost-control layer for self-hosted gateways, not a full billing
product. Limits are configured via env (see Settings). Set QUOTA_ENABLED=false
to disable checks entirely.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.database import UsageDaily

QuotaKind = Literal["chat", "tts_chars", "asr", "asr_bytes", "asr_stream"]


def _utc_today() -> date:
    return datetime.now(timezone.utc).date()


async def get_or_create_usage(db: AsyncSession, user_id: int, day: date | None = None) -> UsageDaily:
    day = day or _utc_today()
    result = await db.execute(
        select(UsageDaily).where(UsageDaily.user_id == user_id, UsageDaily.day == day)
    )
    row = result.scalar_one_or_none()
    if row:
        return row

    stmt = (
        insert(UsageDaily)
        .values(
            user_id=user_id,
            day=day,
            chat_requests=0,
            tts_chars=0,
            asr_requests=0,
            asr_bytes=0,
            asr_stream_sessions=0,
        )
        .on_conflict_do_nothing(constraint="uq_usage_daily_user_day")
        .returning(UsageDaily.id)
    )
    await db.execute(stmt)
    await db.commit()

    result = await db.execute(
        select(UsageDaily).where(UsageDaily.user_id == user_id, UsageDaily.day == day)
    )
    row = result.scalar_one()
    return row


def usage_snapshot(row: UsageDaily, settings: Settings | None = None) -> dict:
    settings = settings or get_settings()
    return {
        "day": row.day.isoformat(),
        "used": {
            "chat_requests": row.chat_requests,
            "tts_chars": row.tts_chars,
            "asr_requests": row.asr_requests,
            "asr_bytes": row.asr_bytes,
            "asr_stream_sessions": row.asr_stream_sessions,
        },
        "limits": {
            "chat_requests": settings.daily_chat_requests,
            "tts_chars": settings.daily_tts_chars,
            "asr_requests": settings.daily_asr_requests,
            "asr_bytes": settings.daily_asr_bytes,
            "asr_stream_sessions": settings.daily_asr_stream_sessions,
        },
        "quota_enabled": settings.quota_enabled,
    }


async def check_and_consume(
    db: AsyncSession,
    user_id: int,
    kind: QuotaKind,
    amount: int = 1,
    settings: Settings | None = None,
) -> UsageDaily:
    """Atomically ensure the user is under quota, then increment the counter.

    Raises HTTP 429 if the daily limit would be exceeded.
    """
    settings = settings or get_settings()
    if not settings.quota_enabled:
        return None  # type: ignore[return-value]

    if amount < 0:
        amount = 0

    day = _utc_today()
    row = await get_or_create_usage(db, user_id, day)

    limits = {
        "chat": (row.chat_requests, settings.daily_chat_requests, "chat_requests"),
        "tts_chars": (row.tts_chars, settings.daily_tts_chars, "tts_chars"),
        "asr": (row.asr_requests, settings.daily_asr_requests, "asr_requests"),
        "asr_bytes": (row.asr_bytes, settings.daily_asr_bytes, "asr_bytes"),
        "asr_stream": (row.asr_stream_sessions, settings.daily_asr_stream_sessions, "asr_stream_sessions"),
    }
    used, limit, field = limits[kind]
    # limit < 0 means unlimited for that counter
    if limit >= 0 and used + amount > limit:
        raise HTTPException(
            status_code=429,
            detail={
                "error": "daily_quota_exceeded",
                "kind": field,
                "used": used,
                "limit": limit,
                "day": day.isoformat(),
            },
        )

    if kind == "chat":
        row.chat_requests += amount
    elif kind == "tts_chars":
        row.tts_chars += amount
    elif kind == "asr":
        row.asr_requests += amount
    elif kind == "asr_bytes":
        row.asr_bytes += amount
    elif kind == "asr_stream":
        row.asr_stream_sessions += amount

    row.updated_at = datetime.utcnow()
    await db.commit()
    await db.refresh(row)
    return row
