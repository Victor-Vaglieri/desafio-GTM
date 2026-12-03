from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy import Engine
    from sqlalchemy.orm import Session, sessionmaker

TEST_JWT_SECRET = "T3st#JwT$S3cr3t!K9mP2vL8nQ4xR7wT5yB3cF6jD1"
TEST_WEBHOOK_SECRET = "W3bh00k#S3cr3t!M7kN2pQ9vX4zB8cD1fG5hJ6lR3"
TEST_DEMO_EMAIL = "demo@desagio.local"
TEST_DEMO_PASSWORD = "DemoPassword123!"


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


@pytest.fixture()
def test_db_url(tmp_path: Path) -> str:
    db_file = tmp_path / "test_payments.db"
    return f"sqlite:///{db_file.as_posix()}"


@pytest.fixture()
def test_settings(monkeypatch: pytest.MonkeyPatch, test_db_url: str) -> Generator[Any, None, None]:
    from app.core.config import Settings, get_settings

    env_values = {
        "APP_ENV": "development",
        "DATABASE_URL": test_db_url,
        "JWT_SECRET_KEY": TEST_JWT_SECRET,
        "JWT_EXPIRE_MINUTES": "60",
        "DEMO_USER_EMAIL": TEST_DEMO_EMAIL,
        "DEMO_USER_PASSWORD": TEST_DEMO_PASSWORD,
        "SEED_DEMO_USER": "true",
        "GATEWAY_MODE": "mock",
        "JUNTOS_SE_FAZ_BASE_URL": "https://www.juntosefaz.com.br/gateway/api/v1",
        "JUNTOS_SE_FAZ_API_TOKEN": "",
        "WEBHOOK_SECRET": TEST_WEBHOOK_SECRET,
        "DB_POOL_SIZE": "3",
        "DB_MAX_OVERFLOW": "5",
        "DB_POOL_DISABLE_PREPARES": "false",
        "LOG_LEVEL": "INFO",
        "LOG_FORMAT": "json",
    }
    for key, value in env_values.items():
        monkeypatch.setenv(key, value)

    if hasattr(get_settings, "cache_clear"):
        get_settings.cache_clear()

    settings = Settings()
    yield settings

    if hasattr(get_settings, "cache_clear"):
        get_settings.cache_clear()


@pytest.fixture()
def db_engine(test_db_url: str, test_settings: Any) -> Generator[Engine, None, None]:
    from sqlalchemy import create_engine

    import app.db.models  # noqa: F401
    from app.db.base import Base
    from app.db.session import build_engine_kwargs

    engine_kwargs = build_engine_kwargs(test_db_url, test_settings)
    engine = create_engine(test_db_url, **engine_kwargs)
    Base.metadata.create_all(bind=engine)
    try:
        yield engine
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture()
def db_session_factory(db_engine: Engine) -> sessionmaker[Session]:
    from sqlalchemy.orm import sessionmaker

    return sessionmaker(
        bind=db_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


@pytest.fixture()
def db_session(db_session_factory: sessionmaker[Session]) -> Generator[Session, None, None]:
    with db_session_factory() as session:
        yield session


@pytest.fixture()
def app(
    test_settings: Any,
    db_session_factory: sessionmaker[Session],
) -> Generator[FastAPI, None, None]:
    import app.main as main_module
    from app.db.session import get_db

    application: FastAPI = (
        main_module.create_app()
        if hasattr(main_module, "create_app") and callable(main_module.create_app)
        else main_module.app
    )

    def _override_get_db() -> Generator[Session, None, None]:
        with db_session_factory() as session:
            yield session

    application.dependency_overrides[get_db] = _override_get_db
    try:
        yield application
    finally:
        application.dependency_overrides.clear()


@pytest.fixture()
def client(app: FastAPI) -> Generator[TestClient, None, None]:
    from fastapi.testclient import TestClient

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def seeded_demo_user(db_session: Session, test_settings: Any) -> Any:
    from app.services.auth_service import seed_demo_user

    user = seed_demo_user(db_session, test_settings)
    assert user is not None, "Expected demo user to be seeded when SEED_DEMO_USER=true and password is set"
    return user
