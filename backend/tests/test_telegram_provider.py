import asyncio

from app.integrations import list_supported_providers


def test_telegram_provider_is_available_via_n8n_without_claiming_live_connection():
    result = asyncio.run(list_supported_providers())
    telegram = next(provider for provider in result["providers"] if provider["id"] == "telegram")

    assert telegram["connection_type"] == "n8n_managed"
    assert telegram["status"] == "configuration_required"
    assert telegram["write_enabled"] is False
    assert "private_chat_allowlist" in telegram["security_requirements"]
