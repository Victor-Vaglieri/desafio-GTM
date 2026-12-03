from __future__ import annotations

import json
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import JSON, DateTime, Numeric, Uuid, inspect
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

# ---------------------------------------------------------------------------
# SQLAlchemy 2 Schema (4 Tables) & Alembic Migrations
# ---------------------------------------------------------------------------


def test_four_core_sqlalchemy_models_exist_and_use_expected_column_types() -> None:
    from app.db.base import Base
    from app.db.models import Payment, PaymentEvent, User, WebhookEvent

    models = (User, Payment, PaymentEvent, WebhookEvent)
    for model in models:
        assert issubclass(model, Base), f"{model.__name__} must inherit from Base"

    table_names = {model.__tablename__ for model in models}
    assert len(table_names) == 4
    assert table_names.issubset(set(Base.metadata.tables.keys()))

    pg_dialect = postgresql.dialect()
    json_columns_found = 0
    numeric_12_2_found = False

    for model in models:
        mapper = inspect(model)
        pk_columns = list(mapper.primary_key)
        assert len(pk_columns) == 1, f"{model.__name__} must define a single primary key column"
        assert isinstance(pk_columns[0].type, Uuid), (
            f"{model.__name__}.{pk_columns[0].name} must use SQLAlchemy Uuid type"
        )

        datetime_columns = [col for col in mapper.columns if isinstance(col.type, DateTime)]
        assert datetime_columns, f"{model.__name__} must define at least one DateTime(timezone=True) column"
        for dt_col in datetime_columns:
            assert dt_col.type.timezone is True, f"{model.__name__}.{dt_col.name} must use DateTime(timezone=True)"

        for col in mapper.columns:
            if isinstance(col.type, JSON):
                json_columns_found += 1
                pg_impl = col.type.dialect_impl(pg_dialect)
                assert isinstance(pg_impl, postgresql.JSONB), (
                    f"{model.__name__}.{col.name} must use JSON().with_variant(JSONB(), 'postgresql')"
                )

            if model is Payment and isinstance(col.type, Numeric):
                if col.type.precision == 12 and col.type.scale == 2:
                    numeric_12_2_found = True

    assert numeric_12_2_found, "Payment model must define a Numeric(12, 2) monetary column"
    assert json_columns_found >= 2, (
        "Models (e.g. PaymentEvent, WebhookEvent) must define JSON/JSONB columns for event payloads"
    )


def test_schema_creates_all_four_tables_in_sqlite_engine(db_engine: Any) -> None:
    from app.db.models import Payment, PaymentEvent, User, WebhookEvent

    inspector = inspect(db_engine)
    existing_tables = set(inspector.get_table_names())
    expected_tables = {
        User.__tablename__,
        Payment.__tablename__,
        PaymentEvent.__tablename__,
        WebhookEvent.__tablename__,
    }
    assert expected_tables.issubset(existing_tables)


def test_alembic_initial_migration_is_configured_for_four_tables(repo_root: Path) -> None:
    from app.db.models import Payment, PaymentEvent, User, WebhookEvent

    assert (repo_root / "alembic.ini").is_file(), "alembic.ini must exist at repository root"
    assert (repo_root / "alembic" / "env.py").is_file(), "alembic/env.py must exist"

    versions_dir = repo_root / "alembic" / "versions"
    assert versions_dir.is_dir(), "alembic/versions directory must exist"

    migration_files = sorted(path for path in versions_dir.glob("*.py") if path.name != "__init__.py")
    assert migration_files, "At least one Alembic migration file must exist in alembic/versions/"

    combined_migrations = "\n".join(file_path.read_text(encoding="utf-8") for file_path in migration_files)
    for model in (User, Payment, PaymentEvent, WebhookEvent):
        assert model.__tablename__ in combined_migrations, (
            f"Alembic migrations must create table {model.__tablename__!r}"
        )


# ---------------------------------------------------------------------------
# Health Endpoint & OpenAPI / Swagger UI
# ---------------------------------------------------------------------------


def test_health_endpoint_returns_200_when_database_is_healthy(client: Any) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "database": "ok",
        "gateway_mode": "mock",
    }


def test_health_endpoint_reflects_staging_gateway_mode(
    monkeypatch: pytest.MonkeyPatch,
    test_settings: Any,
    db_session_factory: sessionmaker[Session],
) -> None:
    from fastapi.testclient import TestClient

    import app.main as main_module
    from app.core.config import get_settings
    from app.db.session import get_db

    monkeypatch.setenv("GATEWAY_MODE", "staging")
    monkeypatch.setenv("JUNTOS_SE_FAZ_API_TOKEN", "staging_test_token_12345")
    if hasattr(get_settings, "cache_clear"):
        get_settings.cache_clear()

    staging_app = (
        main_module.create_app()
        if hasattr(main_module, "create_app") and callable(main_module.create_app)
        else main_module.app
    )

    def _override_get_db() -> Generator[Session, None, None]:
        with db_session_factory() as session:
            yield session

    staging_app.dependency_overrides[get_db] = _override_get_db
    try:
        with TestClient(staging_app) as staging_client:
            response = staging_client.get("/health")
            assert response.status_code == 200
            assert response.json() == {
                "status": "ok",
                "database": "ok",
                "gateway_mode": "staging",
            }
    finally:
        staging_app.dependency_overrides.clear()
        if hasattr(get_settings, "cache_clear"):
            get_settings.cache_clear()


def test_health_endpoint_returns_503_when_database_fails(app: Any) -> None:
    from fastapi.testclient import TestClient

    from app.db.session import get_db

    class _BrokenSession:
        def _fail(self, *args: Any, **kwargs: Any) -> Any:
            raise OperationalError("SELECT 1", {}, Exception("database unreachable"))

        execute = _fail
        scalar = _fail
        scalars = _fail
        connection = _fail

    def _broken_db() -> Generator[_BrokenSession, None, None]:
        yield _BrokenSession()

    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = _broken_db
    try:
        with TestClient(app) as failing_client:
            response = failing_client.get("/health")
            assert response.status_code == 503
            assert response.json() == {
                "status": "degraded",
                "database": "error",
                "gateway_mode": "mock",
            }
    finally:
        if previous_override is not None:
            app.dependency_overrides[get_db] = previous_override
        else:
            app.dependency_overrides.pop(get_db, None)


def test_docs_and_openapi_schema_are_available_with_bearer_security(client: Any) -> None:
    docs_response = client.get("/docs")
    assert docs_response.status_code == 200
    assert "swagger-ui" in docs_response.text.lower()

    openapi_response = client.get("/openapi.json")
    assert openapi_response.status_code == 200
    schema = openapi_response.json()

    assert "openapi" in schema
    assert schema.get("info", {}).get("title") == "GTM Payments API"
    paths = schema.get("paths", {})
    for expected_path in (
        "/health",
        "/api/v1/auth/register",
        "/api/v1/auth/login",
        "/api/v1/auth/me",
    ):
        assert expected_path in paths, f"Expected path {expected_path!r} in OpenAPI schema"

    security_schemes = schema.get("components", {}).get("securitySchemes", {})
    has_bearer_scheme = any(
        isinstance(scheme, dict) and scheme.get("type") == "http" and str(scheme.get("scheme", "")).lower() == "bearer"
        for scheme in security_schemes.values()
    )
    assert has_bearer_scheme, f"OpenAPI schema must expose an HTTP Bearer security scheme, got: {security_schemes!r}"


def test_openapi_description_contains_no_hardcoded_demo_password(
    client: Any,
    test_settings: Any,
) -> None:
    openapi_response = client.get("/openapi.json")
    assert openapi_response.status_code == 200
    schema = openapi_response.json()

    description = str(schema.get("info", {}).get("description", ""))
    serialized = json.dumps(schema)

    assert "/api/v1/auth/login" in description
    assert "DemoPassword123!" not in description
    assert "DemoPassword123!" not in serialized
    if test_settings.demo_user_password:
        assert test_settings.demo_user_password not in description
        assert test_settings.demo_user_password not in serialized
