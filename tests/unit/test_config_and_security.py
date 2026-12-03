from __future__ import annotations

import base64
import json
import logging
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from pydantic import ValidationError

STRONG_PROD_JWT_SECRET = "K9#mP2$vL8@nQ4!xR7^wT5&yB3*cF6+jD1_hZ0"
STRONG_PROD_WEBHOOK_SECRET = "W8#kN2$pQ9@vX4!zB7^cD1&fG5*hJ6+lR3_mS0"
STAGING_API_TOKEN = "juntos_staging_token_9f8e7d6c5b4a3210"

SETTINGS_ENV_KEYS = (
    "APP_ENV",
    "DATABASE_URL",
    "JWT_SECRET_KEY",
    "JWT_EXPIRE_MINUTES",
    "DEMO_USER_EMAIL",
    "DEMO_USER_PASSWORD",
    "SEED_DEMO_USER",
    "GATEWAY_MODE",
    "JUNTOS_SE_FAZ_BASE_URL",
    "JUNTOS_SE_FAZ_API_TOKEN",
    "WEBHOOK_SECRET",
    "DB_POOL_SIZE",
    "DB_MAX_OVERFLOW",
    "DB_POOL_DISABLE_PREPARES",
    "LOG_LEVEL",
    "LOG_FORMAT",
)


def _clear_settings_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in SETTINGS_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


# ---------------------------------------------------------------------------
# Settings & Production Guardrails
# ---------------------------------------------------------------------------


def test_settings_defaults_and_get_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import Settings, get_settings

    _clear_settings_env(monkeypatch)
    if hasattr(get_settings, "cache_clear"):
        get_settings.cache_clear()

    settings = Settings(_env_file=None)
    assert settings.app_env == "development"
    assert settings.gateway_mode == "mock"
    assert settings.juntos_se_faz_base_url == "https://www.juntosefaz.com.br/gateway/api/v1"
    assert settings.jwt_expire_minutes == 60
    assert settings.db_pool_size == 3
    assert settings.db_max_overflow == 5
    assert settings.db_pool_disable_prepares is False

    loaded = get_settings()
    assert isinstance(loaded, Settings)


def test_settings_has_no_hardcoded_secret_defaults_and_generates_ephemeral_dev_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.config import Settings

    _clear_settings_env(monkeypatch)

    # Field defaults in Settings must be empty strings (zero hardcoded credentials in source).
    assert Settings.model_fields["jwt_secret_key"].default == ""
    assert Settings.model_fields["webhook_secret"].default == ""
    assert Settings.model_fields["demo_user_password"].default == ""

    # In development/test without env vars, runtime ephemeral secrets must be generated per instance.
    for local_env in ("development", "test"):
        first = Settings(_env_file=None, app_env=local_env)
        second = Settings(_env_file=None, app_env=local_env)

        assert first.demo_user_password == ""
        assert second.demo_user_password == ""

        assert len(first.jwt_secret_key) >= 32
        assert len(second.jwt_secret_key) >= 32
        assert first.jwt_secret_key != second.jwt_secret_key
        assert "dev-only" not in first.jwt_secret_key.lower()

        assert len(first.webhook_secret) >= 32
        assert len(second.webhook_secret) >= 32
        assert first.webhook_secret != second.webhook_secret
        assert "dev-only" not in first.webhook_secret.lower()

    # Outside development/test, omitted secrets must fail fast (never auto-filled silently).
    for strict_env in ("staging", "production"):
        with pytest.raises((ValidationError, ValueError)):
            Settings(_env_file=None, app_env=strict_env)


@pytest.mark.parametrize(
    "bad_jwt_secret",
    [
        "too-short-secret",  # < 32 characters
        "change-me-in-production-jwt-secret-key-0001",  # placeholder substring
        "CHANGE_ME_IN_PRODUCTION_JWT_SECRET_KEY_0001",  # uppercase placeholder marker
        "your-super-secret-jwt-key-replace-me-1234",  # placeholder substring
        "dev-secret-jwt-key-must-fail-in-production1",  # dev-secret marker
        "insecure-jwt-secret-key-must-fail-prod-0001",  # insecure marker
        "ab12cd34" * 5,  # len 40, only 8 unique chars (< 10)
        "a" * 30 + "bcdefghijk",  # len 40, 11 unique chars, Shannon entropy ~1.64 (< 3.0)
    ],
)
def test_production_rejects_weak_placeholder_or_low_entropy_jwt_secret(
    monkeypatch: pytest.MonkeyPatch,
    bad_jwt_secret: str,
) -> None:
    from app.core.config import Settings

    _clear_settings_env(monkeypatch)

    with pytest.raises((ValidationError, ValueError)):
        Settings(
            _env_file=None,
            app_env="production",
            jwt_secret_key=bad_jwt_secret,
            webhook_secret=STRONG_PROD_WEBHOOK_SECRET,
            gateway_mode="mock",
        )


@pytest.mark.parametrize(
    "bad_jwt_secret",
    [
        "",
        "   ",
        "too-short-staging-secret",
        "CHANGE_ME_JWT_SECRET_KEY_32_CHARS_MINIMUM",
        "change-me-jwt-secret-key-32-chars-minimum",
        "replace-this-jwt-secret-key-with-random-val",
        "dev-secret-jwt-key-not-safe-for-staging-env",
        "insecure-jwt-secret-key-32-chars-minimum-01",
    ],
)
def test_staging_rejects_missing_short_or_placeholder_jwt_secret(
    monkeypatch: pytest.MonkeyPatch,
    bad_jwt_secret: str,
) -> None:
    from app.core.config import Settings

    _clear_settings_env(monkeypatch)

    with pytest.raises((ValidationError, ValueError)):
        Settings(
            _env_file=None,
            app_env="staging",
            jwt_secret_key=bad_jwt_secret,
            webhook_secret=STRONG_PROD_WEBHOOK_SECRET,
            gateway_mode="mock",
        )


@pytest.mark.parametrize(
    "bad_webhook_secret",
    [
        "",
        "short",
        "change-me-webhook-secret-in-production",
        "CHANGE_ME_WEBHOOK_SECRET_IN_PRODUCTION_32",
        "your-webhook-secret-placeholder-value",
        "dev-secret-webhook-key-not-for-production",
        "insecure-webhook-secret-key-not-for-prod1",
        "a" * 40,
    ],
)
def test_production_rejects_weak_or_placeholder_webhook_secret(
    monkeypatch: pytest.MonkeyPatch,
    bad_webhook_secret: str,
) -> None:
    from app.core.config import Settings

    _clear_settings_env(monkeypatch)

    with pytest.raises((ValidationError, ValueError)):
        Settings(
            _env_file=None,
            app_env="production",
            jwt_secret_key=STRONG_PROD_JWT_SECRET,
            webhook_secret=bad_webhook_secret,
            gateway_mode="mock",
        )


@pytest.mark.parametrize(
    "bad_webhook_secret",
    [
        "",
        "   ",
        "short-webhook-secret",
        "CHANGE_ME_WEBHOOK_SECRET_KEY_32_CHARS_MIN",
        "change-me-webhook-secret-key-32-chars-min",
        "replace-webhook-secret-with-strong-random",
        "dev-secret-webhook-signing-key-32-chars-01",
        "insecure-webhook-secret-key-32-chars-min-1",
    ],
)
def test_staging_rejects_missing_short_or_placeholder_webhook_secret(
    monkeypatch: pytest.MonkeyPatch,
    bad_webhook_secret: str,
) -> None:
    from app.core.config import Settings

    _clear_settings_env(monkeypatch)

    with pytest.raises((ValidationError, ValueError)):
        Settings(
            _env_file=None,
            app_env="staging",
            jwt_secret_key=STRONG_PROD_JWT_SECRET,
            webhook_secret=bad_webhook_secret,
            gateway_mode="mock",
        )


def test_staging_rejects_default_secrets_and_accepts_strong_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import Settings

    _clear_settings_env(monkeypatch)

    with pytest.raises((ValidationError, ValueError)):
        Settings(_env_file=None, app_env="staging")

    settings = Settings(
        _env_file=None,
        app_env="staging",
        jwt_secret_key=STRONG_PROD_JWT_SECRET,
        webhook_secret=STRONG_PROD_WEBHOOK_SECRET,
        gateway_mode="mock",
    )
    assert settings.app_env == "staging"


@pytest.mark.parametrize("empty_token", ["", "   "])
def test_production_rejects_staging_gateway_without_api_token(
    monkeypatch: pytest.MonkeyPatch,
    empty_token: str,
) -> None:
    from app.core.config import Settings

    _clear_settings_env(monkeypatch)

    with pytest.raises((ValidationError, ValueError)):
        Settings(
            _env_file=None,
            app_env="production",
            jwt_secret_key=STRONG_PROD_JWT_SECRET,
            webhook_secret=STRONG_PROD_WEBHOOK_SECRET,
            gateway_mode="staging",
            juntos_se_faz_api_token=empty_token,
        )


def test_production_accepts_strong_secrets_and_staging_token(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import Settings

    _clear_settings_env(monkeypatch)

    settings = Settings(
        _env_file=None,
        app_env="production",
        jwt_secret_key=STRONG_PROD_JWT_SECRET,
        webhook_secret=STRONG_PROD_WEBHOOK_SECRET,
        gateway_mode="staging",
        juntos_se_faz_api_token=STAGING_API_TOKEN,
    )
    assert settings.app_env == "production"
    assert settings.gateway_mode == "staging"


# ---------------------------------------------------------------------------
# Security: Password Hashing (Argon2id) & JWT (HS256)
# ---------------------------------------------------------------------------


def test_jwt_algorithm_constant_is_hs256() -> None:
    from app.core.security import JWT_ALGORITHM

    assert JWT_ALGORITHM == "HS256"


def test_password_hashing_uses_argon2id_with_unique_salts() -> None:
    from app.core.security import hash_password, verify_password

    plain = "S3cureP@ssword!2026"
    hash_1 = hash_password(plain)
    hash_2 = hash_password(plain)

    assert hash_1.startswith("$argon2id$")
    assert hash_2.startswith("$argon2id$")
    assert hash_1 != hash_2
    assert verify_password(plain, hash_1) is True
    assert verify_password(plain, hash_2) is True
    assert verify_password("WrongPassword!2026", hash_1) is False
    assert verify_password(plain, "malformed-not-argon2-hash") is False
    assert verify_password(plain, "") is False


def test_jwt_create_and_decode_roundtrip() -> None:
    from app.core.security import JWT_ALGORITHM, create_access_token, decode_access_token

    token = create_access_token(
        subject="user-123",
        secret_key=STRONG_PROD_JWT_SECRET,
        expires_minutes=30,
    )
    header = jwt.get_unverified_header(token)
    assert header["alg"] == JWT_ALGORITHM

    raw_payload = jwt.decode(token, STRONG_PROD_JWT_SECRET, algorithms=[JWT_ALGORITHM])
    assert raw_payload.get("type") == "access"

    payload = decode_access_token(token, secret_key=STRONG_PROD_JWT_SECRET)
    assert payload["sub"] == "user-123"
    assert payload["type"] == "access"
    assert "exp" in payload


def test_jwt_decode_rejects_missing_or_non_access_type_claim() -> None:
    from app.core.security import JWT_ALGORITHM, decode_access_token

    future_exp = int((datetime.now(UTC) + timedelta(minutes=30)).timestamp())

    # Token missing the 'type' claim
    missing_type_token = jwt.encode(
        {"sub": "user-1", "exp": future_exp},
        STRONG_PROD_JWT_SECRET,
        algorithm=JWT_ALGORITHM,
    )
    with pytest.raises((jwt.InvalidTokenError, ValueError)):
        decode_access_token(missing_type_token, secret_key=STRONG_PROD_JWT_SECRET)

    # Token with wrong 'type' claim (e.g. refresh)
    for bad_type in ("refresh", "id", "", None):
        wrong_type_token = jwt.encode(
            {"sub": "user-1", "type": bad_type, "exp": future_exp},
            STRONG_PROD_JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )
        with pytest.raises((jwt.InvalidTokenError, ValueError)):
            decode_access_token(wrong_type_token, secret_key=STRONG_PROD_JWT_SECRET)


def test_jwt_decode_rejects_hs384_alg_none_missing_exp_expired_and_tampered() -> None:
    from app.core.security import decode_access_token

    future_exp = int((datetime.now(UTC) + timedelta(minutes=30)).timestamp())
    past_exp = int((datetime.now(UTC) - timedelta(minutes=5)).timestamp())

    # 1. Token signed with HS384 instead of HS256
    hs384_token = jwt.encode(
        {"sub": "user-1", "type": "access", "exp": future_exp},
        STRONG_PROD_JWT_SECRET,
        algorithm="HS384",
    )
    with pytest.raises((jwt.InvalidTokenError, ValueError)):
        decode_access_token(hs384_token, secret_key=STRONG_PROD_JWT_SECRET)

    # 2. Unsigned token with alg=none
    def _b64url(data: dict[str, object]) -> str:
        raw = json.dumps(data, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    alg_none_token = (
        f"{_b64url({'alg': 'none', 'typ': 'JWT'})}.{_b64url({'sub': 'user-1', 'type': 'access', 'exp': future_exp})}."
    )
    with pytest.raises((jwt.InvalidTokenError, ValueError)):
        decode_access_token(alg_none_token, secret_key=STRONG_PROD_JWT_SECRET)

    # 3. Token missing required exp claim
    no_exp_token = jwt.encode({"sub": "user-1", "type": "access"}, STRONG_PROD_JWT_SECRET, algorithm="HS256")
    with pytest.raises((jwt.InvalidTokenError, ValueError)):
        decode_access_token(no_exp_token, secret_key=STRONG_PROD_JWT_SECRET)

    # 4. Expired token
    expired_token = jwt.encode(
        {"sub": "user-1", "type": "access", "exp": past_exp},
        STRONG_PROD_JWT_SECRET,
        algorithm="HS256",
    )
    with pytest.raises((jwt.InvalidTokenError, ValueError)):
        decode_access_token(expired_token, secret_key=STRONG_PROD_JWT_SECRET)

    # 5. Tampered signature
    valid_token = jwt.encode(
        {"sub": "user-1", "type": "access", "exp": future_exp},
        STRONG_PROD_JWT_SECRET,
        algorithm="HS256",
    )
    parts = valid_token.split(".")
    tampered_sig = ("A" if parts[2][0] != "A" else "B") + parts[2][1:]
    tampered_token = f"{parts[0]}.{parts[1]}.{tampered_sig}"
    with pytest.raises((jwt.InvalidTokenError, ValueError)):
        decode_access_token(tampered_token, secret_key=STRONG_PROD_JWT_SECRET)


# ---------------------------------------------------------------------------
# Structured JSON Logging & Automatic Redaction
# ---------------------------------------------------------------------------


def test_json_logging_formatter_emits_structured_json_and_redacts_secrets() -> None:
    from app.core.logging import JsonFormatter

    formatter = JsonFormatter()
    record = logging.LogRecord(
        name="app.payments",
        level=logging.INFO,
        pathname=__file__,
        lineno=42,
        msg=(
            "Auth attempt Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.secretpayload.sig "
            "password=MyPlainPassword99 token=tok_live_987654 secret=shh_secret_val api_key=key_abc_123"
        ),
        args=(),
        exc_info=None,
    )
    record.password = "ExtraPasswordSecret!"
    record.token = "extra_token_value_123"
    record.secret = "extra_secret_value_456"
    record.authorization = "Bearer another-secret-bearer-token"
    record.api_key = "extra_api_key_789"
    record.payload = {
        "password": "nested_password_value",
        "token": "nested_token_value",
        "secret": "nested_secret_value",
        "authorization": "Bearer nested-bearer-value",
        "api_key": "nested_api_key_value",
        "safe_field": "keep-this-visible",
    }
    record.request_id = "req-001"

    formatted = formatter.format(record)
    parsed = json.loads(formatted)
    assert isinstance(parsed, dict)
    assert parsed.get("level") in ("INFO", "info")
    assert parsed.get("logger") == "app.payments"
    assert "message" in parsed

    leaked_values = (
        "eyJhbGciOiJIUzI1NiJ9.secretpayload.sig",
        "MyPlainPassword99",
        "tok_live_987654",
        "shh_secret_val",
        "key_abc_123",
        "ExtraPasswordSecret!",
        "extra_token_value_123",
        "extra_secret_value_456",
        "another-secret-bearer-token",
        "extra_api_key_789",
        "nested_password_value",
        "nested_token_value",
        "nested_secret_value",
        "nested-bearer-value",
        "nested_api_key_value",
    )
    for secret_val in leaked_values:
        assert secret_val not in formatted, f"Sensitive value leaked into JSON log: {secret_val!r}"

    # Non-sensitive operational metadata should still be preserved.
    assert "req-001" in formatted
    assert "keep-this-visible" in formatted


def test_json_logging_formatter_redacts_signature_fields_recursively() -> None:
    from app.core.logging import JsonFormatter

    formatter = JsonFormatter()
    record = logging.LogRecord(
        name="app.webhooks",
        level=logging.INFO,
        pathname=__file__,
        lineno=99,
        msg=(
            "Webhook received signature=sig_inline_abc123 "
            "webhook_signature=whsig_inline_def456 "
            "X-Webhook-Signature: xwhsig_inline_ghi789"
        ),
        args=(),
        exc_info=None,
    )
    record.signature = "top_level_sig_111"
    record.webhook_signature = "top_level_wh_sig_222"
    record.headers = {
        "X-Webhook-Signature": "hdr_sig_333",
        "x-webhook-signature": "hdr_sig_lower_444",
        "Content-Type": "application/json",
    }
    record.nested = {
        "events": [
            {
                "signature": "list_nested_sig_555",
                "webhook_signature": "list_nested_whsig_666",
                "X-Webhook-Signature": "list_nested_xwhsig_777",
                "event_id": "evt-42",
            }
        ]
    }

    formatted = formatter.format(record)
    parsed = json.loads(formatted)
    assert isinstance(parsed, dict)

    leaked_signatures = (
        "sig_inline_abc123",
        "whsig_inline_def456",
        "xwhsig_inline_ghi789",
        "top_level_sig_111",
        "top_level_wh_sig_222",
        "hdr_sig_333",
        "hdr_sig_lower_444",
        "list_nested_sig_555",
        "list_nested_whsig_666",
        "list_nested_xwhsig_777",
    )
    for sig_val in leaked_signatures:
        assert sig_val not in formatted, f"Signature value leaked into JSON log: {sig_val!r}"

    assert "application/json" in formatted
    assert "evt-42" in formatted


# ---------------------------------------------------------------------------
# Database Engine Kwargs Builder
# ---------------------------------------------------------------------------


def test_build_engine_kwargs_for_sqlite(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import Settings
    from app.db.session import build_engine_kwargs

    _clear_settings_env(monkeypatch)
    settings = Settings(_env_file=None)

    kwargs = build_engine_kwargs("sqlite:///./local.db", settings)
    assert kwargs.get("connect_args", {}).get("check_same_thread") is False
    assert "prepare_threshold" not in kwargs.get("connect_args", {})


def test_build_engine_kwargs_for_postgres_standard_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import Settings
    from app.db.session import build_engine_kwargs

    _clear_settings_env(monkeypatch)
    settings = Settings(
        _env_file=None,
        db_pool_size=4,
        db_max_overflow=6,
        db_pool_disable_prepares=False,
    )

    kwargs = build_engine_kwargs("postgresql+psycopg://user:pass@localhost:5432/payments", settings)
    assert kwargs["pool_pre_ping"] is True
    assert kwargs["pool_size"] == 4
    assert kwargs["max_overflow"] == 6
    assert kwargs.get("pool_recycle", 0) > 0
    assert "prepare_threshold" not in kwargs.get("connect_args", {})


def test_build_engine_kwargs_disables_prepares_on_flag_or_port_6543(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import Settings
    from app.db.session import build_engine_kwargs

    _clear_settings_env(monkeypatch)

    # Case 1: Explicit db_pool_disable_prepares=True on standard port 5432
    settings_flag = Settings(_env_file=None, db_pool_disable_prepares=True)
    kwargs_flag = build_engine_kwargs("postgresql+psycopg://user:pass@localhost:5432/payments", settings_flag)
    assert kwargs_flag["connect_args"]["prepare_threshold"] is None

    # Case 2: Transaction pooler port 6543 even when db_pool_disable_prepares=False
    settings_port = Settings(_env_file=None, db_pool_disable_prepares=False)
    kwargs_port = build_engine_kwargs("postgresql+psycopg://user:pass@pooler.example.com:6543/postgres", settings_port)
    assert kwargs_port["connect_args"]["prepare_threshold"] is None
