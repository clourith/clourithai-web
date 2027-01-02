import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import telegram_delivery


def test_telegram_status_reports_only_configuration(monkeypatch):
    monkeypatch.setattr(telegram_delivery.settings, "telegram_bot_token", "never-return-this")
    monkeypatch.setattr(telegram_delivery.settings, "telegram_owner_chat_id", "123456")
    result = asyncio.run(telegram_delivery.telegram_status(SimpleNamespace()))
    assert result == {"configured": True, "enabled": True}
    assert "never-return-this" not in str(result)


def test_telegram_send_requires_configured_owner_destination(monkeypatch):
    monkeypatch.setattr(telegram_delivery.settings, "telegram_bot_token", "")
    monkeypatch.setattr(telegram_delivery.settings, "telegram_owner_chat_id", "123456")
    monkeypatch.setattr(telegram_delivery, "validate_csrf", lambda _request: None)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(telegram_delivery.send_telegram_message(
            telegram_delivery.TelegramSendRequest(text="hello"), None, SimpleNamespace()
        ))
    assert exc.value.status_code == 503


def test_telegram_send_uses_fixed_owner_chat_and_hides_token(monkeypatch):
    monkeypatch.setattr(telegram_delivery.settings, "telegram_bot_token", "test-bot-token")
    monkeypatch.setattr(telegram_delivery.settings, "telegram_owner_chat_id", "123456")
    monkeypatch.setattr(telegram_delivery, "validate_csrf", lambda _request: None)
    calls = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"ok": True, "result": {"message_id": 77}}

    class FakeClient:
        def __init__(self, **kwargs):
            assert kwargs == {"timeout": 12.0, "follow_redirects": False}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, url, json):
            calls["url"] = url
            calls["json"] = json
            return FakeResponse()

    monkeypatch.setattr(telegram_delivery.httpx, "AsyncClient", FakeClient)
    result = asyncio.run(telegram_delivery.send_telegram_message(
        telegram_delivery.TelegramSendRequest(text="Respuesta de ClourithAI"),
        None,
        SimpleNamespace(),
    ))

    assert calls["url"] == "https://api.telegram.org/bottest-bot-token/sendMessage"
    assert calls["json"] == {"chat_id": "123456", "text": "Respuesta de ClourithAI"}
    assert result == {"sent": True, "message_id": 77}
