from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, status
from fastapi.responses import JSONResponse
from sqlalchemy import inspect, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.v1.router import api_v1_router
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.models import User
from app.db.session import get_db, get_engine, get_session_factory
from app.schemas.health import HealthResponse
from app.services.auth_service import seed_demo_user

logger = logging.getLogger(__name__)

_API_DESCRIPTION = """
Payments API built with FastAPI, SQLAlchemy 2, PostgreSQL 16, structured JSON logging, and HS256 JWT authentication.

### Quickstart in Swagger UI (`/docs`)
1. Configure `DEMO_USER_EMAIL` and `DEMO_USER_PASSWORD` in `.env` (for optional startup seeding) or register a new
   account via **`POST /api/v1/auth/register`**.
2. Call **`POST /api/v1/auth/login`** with your credentials and copy the returned `access_token`.
3. Click **Authorize** at the top-right, provide the Bearer token in the HTTP Bearer field, and invoke protected
   endpoints under **Authentication** and **Payments**.

### Payments & Idempotency
- Pass an `Idempotency-Key` header on **`POST /api/v1/payments`** to safely retry payment creation without
  duplicates (replays return `200 OK` with `X-Idempotency-Replayed: true`; conflicting payloads return `409 Conflict`).
- Lifecycle transitions (**`/approve`**, **`/decline`**, **`/cancel`**, **`/refund`**) are enforced by a strict state
  machine before invoking the payment gateway.

### Inbound Webhooks
- **`POST /api/v1/webhooks/payments`** authenticates requests via HMAC-SHA256 (`X-Webhook-Signature: sha256=<hex>` or
  `<hex>`) computed over the exact raw request body bytes using `WEBHOOK_SECRET`, enforces a 32 KB payload limit, and
  deduplicates deliveries by `event_id`.
""".strip()

_OPENAPI_TAGS: list[dict[str, str]] = [
    {
        "name": "Health",
        "description": "Service and database readiness checks.",
    },
    {
        "name": "Authentication",
        "description": "User registration, HS256 JWT login, and authenticated profile inspection.",
    },
    {
        "name": "Payments",
        "description": "User-scoped payment creation, listing, sync, lifecycle actions, and audit events.",
    },
    {
        "name": "Webhooks",
        "description": "HMAC-SHA256 authenticated inbound gateway notifications with atomic deduplication.",
    },
]


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(level=settings.log_level, log_format=settings.log_format)

    engine = get_engine(settings)
    try:
        if inspect(engine).has_table(User.__tablename__):
            session_factory = get_session_factory(settings)
            with session_factory() as session:
                seeded_user = seed_demo_user(session, settings)
            if seeded_user is not None:
                logger.info("Startup demo user seed verified")
    except SQLAlchemyError:
        logger.warning("Skipping demo user seed during startup because database is unavailable")

    try:
        yield
    finally:
        engine.dispose()


def create_app() -> FastAPI:
    """Application factory for the FastAPI service."""
    application = FastAPI(
        title="Deságio Payments API",
        version="0.1.0",
        description=_API_DESCRIPTION,
        openapi_tags=_OPENAPI_TAGS,
        lifespan=_lifespan,
    )

    @application.get(
        "/health",
        tags=["Health"],
        summary="Check API and database health",
        response_model=HealthResponse,
        responses={
            200: {"model": HealthResponse, "description": "Service and database are healthy."},
            503: {"model": HealthResponse, "description": "Database connectivity check failed."},
        },
    )
    def healthcheck(
        db: Session = Depends(get_db),
        settings: Settings = Depends(get_settings),
    ) -> JSONResponse:
        try:
            db.execute(text("SELECT 1"))
        except SQLAlchemyError:
            logger.warning("Database health check failed")
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={
                    "status": "degraded",
                    "database": "error",
                    "gateway_mode": settings.gateway_mode,
                },
            )
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "status": "ok",
                "database": "ok",
                "gateway_mode": settings.gateway_mode,
            },
        )

    application.include_router(api_v1_router, prefix="/api/v1")
    return application


app = create_app()
