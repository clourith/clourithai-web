import base64
import binascii

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "ClourithAI Core API"
    environment: str = "development"
    api_token: str = ""
    bootstrap_admin_username: str = "admin"
    admin_password_hash: str = ""
    admin_password_hash_b64: str = ""
    auth_pepper: str = ""
    credentials_encryption_key: str = ""
    auth_session_hours: int = 12
    trusted_proxy_ips: str = ""
    ollama_base_url: str = "http://ollama-api:11434"
    ollama_model: str = "qwen2.5:3b"
    image_backend_url: str = ""
    allowed_origins: str = "https://app.clourithai.es"
    request_timeout_seconds: float = 120.0
    database_url: str = "sqlite+aiosqlite:///./clourithai.db"
    conversation_context_messages: int = 20
    n8n_webhook_base_url: str = ""
    automation_webhook_secret: str = ""
    automation_timeout_seconds: float = 20.0
    automation_callback_timeout_seconds: float = 3600.0
    automation_worker_poll_seconds: float = 1.0
    file_storage_path: str = "/data/clourithai/files"
    max_upload_bytes: int = 26214400
    max_user_storage_bytes: int = 1073741824
    voice_worker_url: str = "http://voice-worker:8090"
    voice_worker_secret: str = ""
    voice_max_audio_bytes: int = 20971520
    searxng_base_url: str = ""
    web_research_timeout_seconds: float = 15.0
    coolify_base_url: str = "http://coolify:8080/api/v1"
    coolify_api_token: str = ""
    telegram_bot_token: str = ""
    telegram_owner_chat_id: str = ""

    @property
    def resolved_admin_password_hash(self) -> str:
        """Prefer a base64-encoded Argon2 hash to avoid Compose interpreting '$'."""
        encoded = self.admin_password_hash_b64.strip()
        if not encoded:
            return self.admin_password_hash.strip()
        try:
            decoded = base64.b64decode(encoded, altchars=b"-_", validate=True)
            return decoded.decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
            raise ValueError("ADMIN_PASSWORD_HASH_B64 must contain a valid base64-encoded UTF-8 Argon2 hash") from exc


settings = Settings()
