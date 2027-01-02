from __future__ import annotations

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.auth import require_admin, validate_csrf
from app.config import settings
from app.db import User

router = APIRouter(prefix="/api/v1/telegram", tags=["telegram"])


class TelegramSendRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    model_config = ConfigDict(extra="forbid")


@router.get("/status")
async def telegram_status(admin: User = Depends(require_admin)):
    """Expose readiness only; never return the bot token or destination ID."""
    configured = bool(
        settings.telegram_bot_token.strip()
        and settings.telegram_owner_chat_id.strip().isdigit()
    )
    return {"configured": configured, "enabled": configured}


@router.post("/send")
async def send_telegram_message(
    payload: TelegramSendRequest,
    request: Request,
    admin: User = Depends(require_admin),
):
    """Send an explicitly selected web-chat response to the administrator's private Telegram chat."""
    validate_csrf(request)
    token = settings.telegram_bot_token.strip()
    chat_id = settings.telegram_owner_chat_id.strip()
    if not token or not chat_id.isdigit():
        raise HTTPException(status_code=503, detail="Telegram delivery is not configured")

    try:
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=False) as client:
            response = await client.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={"chat_id": chat_id, "text": payload.text},
            )
            response.raise_for_status()
            result = response.json()
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="Telegram did not respond in time")
    except (httpx.HTTPError, ValueError):
        raise HTTPException(status_code=502, detail="Could not deliver the message to Telegram")

    if not isinstance(result, dict) or result.get("ok") is not True:
        raise HTTPException(status_code=502, detail="Telegram rejected the message")
    return {"sent": True, "message_id": (result.get("result") or {}).get("message_id")}
