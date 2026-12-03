from __future__ import annotations

import math
import secrets
from collections import Counter
from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_MIN_SECRET_LENGTH = 32
_MIN_UNIQUE_CHARS = 10
_MIN_SHANNON_ENTROPY = 3.0

_FORBIDDEN_SECRET_SUBSTRINGS: tuple[str, ...] = (
    "change-me",
    "change_me",
    "changeme",
    "your-",
    "your_",
    "replace",
    "placeholder",
    "example",
    "default",
    "dev-only",
    "dev-secret",
    "dev_secret",
    "insecure",
    "secret-key-here",
    "test-secret",
)

_FORBIDDEN_SEQUENCES: tuple[str, ...] = (
    "01234567",
    "12345678",
    "23456789",
    "abcdefgh",
    "qwertyui",
    "asdfghjk",
    "zxcvbnml",
)


def _shannon_entropy(value: str) -> float:
    if not value:
        return 0.0
    counts = Counter(value)
    length = len(value)
    return -sum((count / length) * math.log2(count / length) for count in counts.values())


def _is_repeating_pattern(value: str) -> bool:
    length = len(value)
    for period in range(1, min(9, (length // 2) + 1)):
        if value == (value[:period] * ((length // period) + 1))[:length]:
            return True
    return False


def _validate_non_dev_secret(value: str, field_name: str, app_env: str) -> None:
    stripped = value.strip()
    if len(stripped) < _MIN_SECRET_LENGTH:
        raise ValueError(f"{field_name} must be at least {_MIN_SECRET_LENGTH} characters in {app_env}.")

    lowered = stripped.lower()
    for marker in _FORBIDDEN_SECRET_SUBSTRINGS:
        if marker in lowered:
            raise ValueError(f"{field_name} must not contain placeholder marker {marker!r} in {app_env}.")

    for sequence in _FORBIDDEN_SEQUENCES:
        if sequence in lowered:
            raise ValueError(f"{field_name} must not contain predictable sequences in {app_env}.")

    if _is_repeating_pattern(stripped):
        raise ValueError(f"{field_name} must not be a repeating pattern in {app_env}.")

    if len(set(stripped)) < _MIN_UNIQUE_CHARS:
        raise ValueError(f"{field_name} must contain at least {_MIN_UNIQUE_CHARS} unique characters in {app_env}.")

    if _shannon_entropy(stripped) < _MIN_SHANNON_ENTROPY:
        raise ValueError(
            f"{field_name} must have Shannon entropy >= {_MIN_SHANNON_ENTROPY:.1f} bits/char in {app_env}."
        )


class Settings(BaseSettings):
    """Application settings loaded from environment variables and optional .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: Literal["development", "test", "staging", "production"] = "development"
    database_url: str = "sqlite:///./payments.db"

    jwt_secret_key: str = ""
    jwt_expire_minutes: int = Field(default=60, ge=1)

    demo_user_email: str = "demo@desagio.local"
    demo_user_password: str = ""
    seed_demo_user: bool = True

    gateway_mode: Literal["mock", "staging"] = "mock"
    juntos_se_faz_base_url: str = "https://www.juntosefaz.com.br/gateway/api/v1"
    juntos_se_faz_api_token: str = ""

    webhook_secret: str = ""

    db_pool_size: int = Field(default=3, ge=1)
    db_max_overflow: int = Field(default=5, ge=0)
    db_pool_disable_prepares: bool = False

    log_level: str = "INFO"
    log_format: Literal["json", "text"] = "json"

    @field_validator("app_env", "gateway_mode", "log_format", mode="before")
    @classmethod
    def _normalize_lower(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @model_validator(mode="after")
    def _enforce_non_dev_guardrails(self) -> Settings:
        if self.app_env in {"development", "test"}:
            if not self.jwt_secret_key.strip():
                self.jwt_secret_key = secrets.token_urlsafe(32)
            if not self.webhook_secret.strip():
                self.webhook_secret = secrets.token_urlsafe(24)
            return self

        _validate_non_dev_secret(self.jwt_secret_key, "JWT_SECRET_KEY", self.app_env)
        _validate_non_dev_secret(self.webhook_secret, "WEBHOOK_SECRET", self.app_env)
        if self.gateway_mode == "staging" and not self.juntos_se_faz_api_token.strip():
            raise ValueError(
                f"JUNTOS_SE_FAZ_API_TOKEN must be configured when GATEWAY_MODE='staging' in {self.app_env}."
            )
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the cached Settings instance."""
    return Settings()
