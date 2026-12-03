from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

# ---------------------------------------------------------------------------
# Demo User Seeding Idempotency
# ---------------------------------------------------------------------------


def test_seed_demo_user_is_strictly_idempotent(
    db_session: Session,
    test_settings: Any,
) -> None:
    from app.core.security import verify_password
    from app.db.models import User
    from app.services.auth_service import seed_demo_user

    first_user = seed_demo_user(db_session, test_settings)
    second_user = seed_demo_user(db_session, test_settings)

    assert first_user is not None
    assert second_user is not None
    count = db_session.scalar(select(func.count()).select_from(User).where(User.email == test_settings.demo_user_email))
    assert count == 1
    assert first_user.id == second_user.id
    assert first_user.email == test_settings.demo_user_email
    assert first_user.password_hash != test_settings.demo_user_password
    assert verify_password(test_settings.demo_user_password, first_user.password_hash) is True


@pytest.mark.parametrize(
    "invalid_demo_password",
    [
        "",
        "   ",
        "CHANGE_ME_DEMO_PASSWORD",
        "CHANGE_ME_DEMO_USER_PASSWORD",
        "replace-demo-password",
    ],
)
def test_seed_demo_user_skips_when_password_is_empty_or_placeholder(
    db_session: Session,
    test_db_url: str,
    invalid_demo_password: str,
) -> None:
    from app.core.config import Settings
    from app.db.models import User
    from app.services.auth_service import seed_demo_user

    target_email = "skipped-demo@desagio.local"
    settings = Settings(
        _env_file=None,
        app_env="development",
        database_url=test_db_url,
        demo_user_email=target_email,
        demo_user_password=invalid_demo_password,
        seed_demo_user=True,
    )

    result = seed_demo_user(db_session, settings)
    assert result is None
    count = db_session.scalar(select(func.count()).select_from(User).where(User.email == target_email))
    assert count == 0


def test_seed_demo_user_skips_when_seed_flag_is_false(
    db_session: Session,
    test_db_url: str,
) -> None:
    from app.core.config import Settings
    from app.db.models import User
    from app.services.auth_service import seed_demo_user

    target_email = "disabled-demo@desagio.local"
    settings = Settings(
        _env_file=None,
        app_env="development",
        database_url=test_db_url,
        demo_user_email=target_email,
        demo_user_password="ExplicitStrongPassword123!",
        seed_demo_user=False,
    )

    result = seed_demo_user(db_session, settings)
    assert result is None
    count = db_session.scalar(select(func.count()).select_from(User).where(User.email == target_email))
    assert count == 0


# ---------------------------------------------------------------------------
# POST /api/v1/auth/register
# ---------------------------------------------------------------------------


def test_register_creates_user_and_never_returns_password_hash(client: Any) -> None:
    payload = {
        "email": "alice@example.com",
        "password": "StrongPassword123!",
        "full_name": "Alice Silva",
    }
    response = client.post("/api/v1/auth/register", json=payload)

    assert response.status_code == 201
    data = response.json()
    assert data["id"]
    assert data["email"] == "alice@example.com"
    assert data["full_name"] == "Alice Silva"
    assert "password_hash" not in data
    assert "password" not in data
    assert "password_hash" not in response.text
    assert payload["password"] not in response.text


def test_register_rejects_duplicate_email_with_409(client: Any) -> None:
    payload = {
        "email": "bob@example.com",
        "password": "StrongPassword123!",
        "full_name": "Bob Costa",
    }
    first_response = client.post("/api/v1/auth/register", json=payload)
    assert first_response.status_code == 201

    duplicate_response = client.post("/api/v1/auth/register", json=payload)
    assert duplicate_response.status_code == 409


def test_register_rejects_short_password_with_422(client: Any) -> None:
    response = client.post(
        "/api/v1/auth/register",
        json={
            "email": "shortpass@example.com",
            "password": "1234567",  # 7 chars (< 8)
            "full_name": "Short Pass",
        },
    )
    assert response.status_code == 422


# ---------------------------------------------------------------------------
# POST /api/v1/auth/login
# ---------------------------------------------------------------------------


def test_login_returns_bearer_token_user_profile_and_no_store_header(
    client: Any,
    test_settings: Any,
) -> None:
    register_payload = {
        "email": "carol@example.com",
        "password": "ValidPassword123!",
        "full_name": "Carol Lima",
    }
    reg_response = client.post("/api/v1/auth/register", json=register_payload)
    assert reg_response.status_code == 201

    login_response = client.post(
        "/api/v1/auth/login",
        json={
            "email": register_payload["email"],
            "password": register_payload["password"],
        },
    )
    assert login_response.status_code == 200
    assert "no-store" in login_response.headers.get("cache-control", "").lower()

    body = login_response.json()
    assert isinstance(body["access_token"], str) and len(body["access_token"]) > 20
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == test_settings.jwt_expire_minutes * 60
    assert set(body["user"].keys()) >= {"id", "email", "full_name"}
    assert body["user"]["email"] == register_payload["email"]
    assert body["user"]["full_name"] == register_payload["full_name"]
    assert "password_hash" not in body["user"]


def test_login_works_with_seeded_demo_user(
    client: Any,
    seeded_demo_user: Any,
    test_settings: Any,
) -> None:
    login_response = client.post(
        "/api/v1/auth/login",
        json={
            "email": test_settings.demo_user_email,
            "password": test_settings.demo_user_password,
        },
    )
    assert login_response.status_code == 200
    assert "no-store" in login_response.headers.get("cache-control", "").lower()

    body = login_response.json()
    assert body["token_type"] == "bearer"
    assert body["access_token"]
    assert body["user"]["email"] == test_settings.demo_user_email
    assert str(body["user"]["id"]) == str(seeded_demo_user.id)


def test_login_rejects_invalid_credentials_with_401(
    client: Any,
    seeded_demo_user: Any,
    test_settings: Any,
) -> None:
    wrong_password = client.post(
        "/api/v1/auth/login",
        json={
            "email": test_settings.demo_user_email,
            "password": "WrongPassword999!",
        },
    )
    assert wrong_password.status_code == 401

    unknown_user = client.post(
        "/api/v1/auth/login",
        json={
            "email": "nonexistent@example.com",
            "password": "AnyPassword123!",
        },
    )
    assert unknown_user.status_code == 401


# ---------------------------------------------------------------------------
# GET /api/v1/auth/me
# ---------------------------------------------------------------------------


def test_me_requires_valid_bearer_token_and_returns_401_otherwise(
    client: Any,
    seeded_demo_user: Any,
    test_settings: Any,
) -> None:
    # Missing Authorization header
    no_token_resp = client.get("/api/v1/auth/me")
    assert no_token_resp.status_code == 401

    # Malformed token
    invalid_token_resp = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": "Bearer invalid.jwt.token"},
    )
    assert invalid_token_resp.status_code == 401

    # Expired token signed with the right secret
    expired_token = jwt.encode(
        {
            "sub": str(seeded_demo_user.id),
            "type": "access",
            "exp": int((datetime.now(UTC) - timedelta(minutes=10)).timestamp()),
        },
        test_settings.jwt_secret_key,
        algorithm="HS256",
    )
    expired_resp = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {expired_token}"},
    )
    assert expired_resp.status_code == 401

    # Token signed with wrong secret
    wrong_secret_token = jwt.encode(
        {
            "sub": str(seeded_demo_user.id),
            "type": "access",
            "exp": int((datetime.now(UTC) + timedelta(minutes=30)).timestamp()),
        },
        "WrongSecretKeyThatDoesNotMatchConfiguredKey12345!",
        algorithm="HS256",
    )
    wrong_secret_resp = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {wrong_secret_token}"},
    )
    assert wrong_secret_resp.status_code == 401


def test_me_returns_authenticated_user_profile_with_valid_bearer_token(
    client: Any,
    seeded_demo_user: Any,
    test_settings: Any,
) -> None:
    login_response = client.post(
        "/api/v1/auth/login",
        json={
            "email": test_settings.demo_user_email,
            "password": test_settings.demo_user_password,
        },
    )
    assert login_response.status_code == 200
    access_token = login_response.json()["access_token"]

    me_response = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert me_response.status_code == 200
    profile = me_response.json()
    assert str(profile["id"]) == str(seeded_demo_user.id)
    assert profile["email"] == test_settings.demo_user_email
    assert "full_name" in profile
    assert "password_hash" not in profile
