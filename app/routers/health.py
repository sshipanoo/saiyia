from fastapi import APIRouter
from sqlalchemy import text

from app.config import get_settings
from app.database import AsyncSessionLocal

router = APIRouter()
settings = get_settings()


@router.get("/health")
async def health_check():
    """Liveness + basic readiness: process up, DB reachable, provider keys present."""
    db_ok = False
    db_error = None
    try:
        async with AsyncSessionLocal() as session:
            await session.execute(text("SELECT 1"))
            db_ok = True
    except Exception as exc:
        db_error = str(exc)

    providers = {
        "chat": settings.chat_provider,
        "tts": settings.tts_provider,
        "asr": settings.asr_provider,
    }
    keys = {
        "alibaba_configured": bool(settings.alibaba_api_key),
        "openai_configured": bool(settings.openai_api_key),
    }

    status = "ok" if db_ok else "degraded"
    body = {
        "status": status,
        "service": "saiyia",
        "version": "1.0.1",
        "database": "ok" if db_ok else "error",
        "providers": providers,
        "keys": keys,
    }
    if db_error and settings.debug:
        body["database_error"] = db_error
    return body
