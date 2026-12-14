"""Typed, side-effect-free application configuration."""

import logging
import re
import secrets
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_DIR = Path(__file__).resolve().parents[2]
# Values published in this repository; they must never sign a session.
PLACEHOLDER_SECRETS = {
    "", "dev-only-change-me", "replace-this-local-development-secret-at-least-32-characters",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(PROJECT_DIR / ".env"),),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    environment: str = Field(
        default="development",
        validation_alias=AliasChoices("ENVIRONMENT", "AURA_ENVIRONMENT"),
    )
    base_dir: Path = Field(default=PROJECT_DIR, validation_alias="BASE_DIR")
    data_dir: Path | None = Field(default=None, validation_alias="DATA_DIR")
    database_url: str | None = Field(default=None, validation_alias="DATABASE_URL")
    db_path: Path | None = Field(default=None, validation_alias="DB_PATH")
    uploads_dir: Path | None = Field(default=None, validation_alias="UPLOADS_DIR")
    logs_dir: Path | None = Field(default=None, validation_alias="LOGS_DIR")

    agent_context_window: int = Field(default=8192, validation_alias="AURA_CONTEXT_WINDOW")
    agent_max_output_tokens: int = Field(default=1200, validation_alias="AURA_MAX_OUTPUT_TOKENS")
    agent_max_steps: int = Field(default=8, validation_alias="AURA_MAX_STEPS")

    host: str = Field(default="127.0.0.1", validation_alias="HOST")
    port: int = Field(default=8000, validation_alias="PORT")
    reload: bool = Field(default=False, validation_alias="RELOAD")
    log_level: str = Field(default="INFO", validation_alias="LOG_LEVEL")
    auth_secret_key: str = Field(default="dev-only-change-me", validation_alias="AUTH_SECRET_KEY")
    auth_secret_key_file: Path | None = Field(default=None, validation_alias="AUTH_SECRET_KEY_FILE")
    auth_bootstrap_token: str | None = Field(default=None, validation_alias="AUTH_BOOTSTRAP_TOKEN")
    access_token_expire_minutes: int = Field(default=30, validation_alias="ACCESS_TOKEN_EXPIRE_MINUTES")
    allowed_origins: str = Field(
        default="http://127.0.0.1:8000,http://localhost:8000",
        validation_alias="ALLOWED_ORIGINS",
    )
    # Extra names AURA may be addressed by, besides localhost, plain addresses and ALLOWED_ORIGINS.
    allowed_hosts: str = Field(default="", validation_alias="ALLOWED_HOSTS")
    # first: only until somebody has an account. open: anybody who can reach AURA. closed: nobody.
    registration: Literal["first", "open", "closed"] = Field(default="first", validation_alias="AURA_REGISTRATION")
    # Where this computer's Ollama answers. Only whoever runs AURA can set it.
    ollama_url: str = Field(default="http://127.0.0.1:11434", validation_alias="AURA_OLLAMA_URL")

    # Tesseract is found by itself in the usual places. Languages are its own codes, joined with "+".
    tesseract_path: str | None = Field(default=None, validation_alias="AURA_TESSERACT_PATH")
    ocr_languages: str = Field(default="eng", validation_alias="AURA_OCR_LANGUAGES")

    max_upload_size: int = 50 * 1024 * 1024
    reminder_scheduler_enabled: bool = Field(default=True, validation_alias="REMINDER_SCHEDULER_ENABLED")
    reminder_poll_interval_seconds: int = Field(default=10, validation_alias="REMINDER_POLL_INTERVAL_SECONDS")
    reminder_max_attempts: int = Field(default=3, validation_alias="REMINDER_MAX_ATTEMPTS")
    reminder_processing_timeout_seconds: int = Field(default=300, validation_alias="REMINDER_PROCESSING_TIMEOUT_SECONDS")
    reminder_retry_delay_seconds: int = Field(default=60, validation_alias="REMINDER_RETRY_DELAY_SECONDS")
    reminder_delivery_timeout_seconds: float = Field(default=5.0, validation_alias="REMINDER_DELIVERY_TIMEOUT_SECONDS")
    websocket_max_message_bytes: int = Field(default=4096, validation_alias="WEBSOCKET_MAX_MESSAGE_BYTES")
    websocket_heartbeat_interval_seconds: int = Field(default=30, validation_alias="WEBSOCKET_HEARTBEAT_INTERVAL_SECONDS")
    websocket_outbound_queue_size: int = Field(default=32, validation_alias="WEBSOCKET_OUTBOUND_QUEUE_SIZE")

    @field_validator("environment")
    @classmethod
    def validate_environment(cls, value: str) -> str:
        value = value.lower().strip()
        if value not in {"development", "test", "production"}:
            raise ValueError("ENVIRONMENT must be development, test, or production")
        return value

    @field_validator("auth_secret_key_file", mode="before")
    @classmethod
    def normalize_secret_file(cls, value: object) -> object:
        return None if value is None or not str(value).strip() else value

    @field_validator("registration", mode="before")
    @classmethod
    def normalize_registration(cls, value: object) -> object:
        return str(value).strip().lower() or "first" if isinstance(value, str) else value

    @field_validator("ollama_url")
    @classmethod
    def validate_ollama_url(cls, value: str) -> str:
        value = value.strip().rstrip("/") or "http://127.0.0.1:11434"
        if not re.fullmatch(r"https?://(?:[a-z0-9.-]+|\[[0-9a-f:]+\])(?::\d{1,5})?", value, re.I):
            raise ValueError("AURA_OLLAMA_URL must be an address like http://host.docker.internal:11434")
        return value

    @field_validator("port")
    @classmethod
    def validate_port(cls, value: int) -> int:
        if not 1 <= value <= 65535:
            raise ValueError("PORT must be between 1 and 65535")
        return value

    @field_validator(
        "agent_context_window", "agent_max_output_tokens", "agent_max_steps", "max_upload_size",
        "access_token_expire_minutes",
        "reminder_poll_interval_seconds", "reminder_max_attempts",
        "reminder_processing_timeout_seconds", "reminder_retry_delay_seconds",
        "reminder_delivery_timeout_seconds",
        "websocket_max_message_bytes", "websocket_heartbeat_interval_seconds",
        "websocket_outbound_queue_size",
    )
    @classmethod
    def validate_positive(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("configuration values must be positive")
        return value

    @model_validator(mode="after")
    def validate_combinations(self) -> "Settings":
        if self.auth_secret_key_file:
            try:
                secret_from_file = self.auth_secret_key_file.read_text(encoding="utf-8").strip()
            except OSError as exc:
                raise ValueError("AUTH_SECRET_KEY_FILE could not be read") from exc
            if not secret_from_file:
                raise ValueError("AUTH_SECRET_KEY_FILE is empty")
            object.__setattr__(self, "auth_secret_key", secret_from_file)
        if self.agent_max_output_tokens >= self.agent_context_window:
            raise ValueError("AURA_MAX_OUTPUT_TOKENS must be smaller than AURA_CONTEXT_WINDOW")
        if self.environment == "production":
            if self.auth_secret_key in PLACEHOLDER_SECRETS or len(self.auth_secret_key) < 32:
                raise ValueError("AUTH_SECRET_KEY must be a unique value of at least 32 characters in production")
            if not self.allowed_origins.strip() or "*" in self.allowed_origins:
                raise ValueError("ALLOWED_ORIGINS must explicitly list origins in production")
            if self.reload:
                raise ValueError("RELOAD must be false in production")
        return self

    def model_post_init(self, __context: object, /) -> None:
        base = self.base_dir.resolve()
        data = (self.data_dir or base / "data").resolve()
        object.__setattr__(self, "base_dir", base)
        object.__setattr__(self, "data_dir", data)
        object.__setattr__(self, "db_path", (self.db_path or data / "aura.db").resolve())
        object.__setattr__(self, "uploads_dir", (self.uploads_dir or data / "uploads").resolve())
        object.__setattr__(self, "logs_dir", (self.logs_dir or data / "logs").resolve())

    @property
    def cors_allowed_origins(self) -> list[str]:
        return [origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()]

    @property
    def frontend_dir(self) -> Path:
        return self.base_dir / "frontend"

    @property
    def resolved_database_url(self) -> str:
        return self.database_url or f"sqlite:///{self.db_path.as_posix()}"

    def init_dirs(self) -> None:
        for directory in (self.data_dir, self.uploads_dir, self.logs_dir):
            directory.mkdir(parents=True, exist_ok=True)
        if self.environment == "development" and self.auth_secret_key in PLACEHOLDER_SECRETS:
            object.__setattr__(self, "auth_secret_key", self._local_signing_key())

    def _local_signing_key(self) -> str:
        """A random key kept beside the database, so the public default never signs anything."""
        path = self.data_dir / "signing.key"
        if not path.is_file():
            path.write_text(secrets.token_urlsafe(48), encoding="utf-8")
            path.chmod(0o600)
        return path.read_text(encoding="utf-8").strip()

    def setup_logging(self) -> None:
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        logging.basicConfig(
            level=getattr(logging, self.log_level.upper(), logging.INFO),
            format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
            handlers=[logging.FileHandler(self.logs_dir / "aura.log"), logging.StreamHandler()],
        )


config = Settings()
logger = logging.getLogger(__name__)
