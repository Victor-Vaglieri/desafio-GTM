from __future__ import annotations

import uuid
from collections.abc import Generator

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.security import decode_access_token
from app.db.models import User
from app.db.session import get_db
from app.gateway.base import PaymentGatewayClient
from app.gateway.factory import get_payment_gateway_client
from app.services.auth_service import get_user_by_id

bearer_scheme = HTTPBearer(
    auto_error=False,
    scheme_name="HTTPBearer",
    description="JWT access token obtained from POST /api/v1/auth/login.",
)


def _unauthorized(detail: str = "Could not validate credentials.") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> User:
    """Resolve and return the authenticated active user from a Bearer JWT token."""
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise _unauthorized("Missing or invalid authorization token.")

    try:
        payload = decode_access_token(credentials.credentials, secret_key=settings.jwt_secret_key)
        user_id = uuid.UUID(str(payload["sub"]))
    except (jwt.InvalidTokenError, ValueError) as exc:
        raise _unauthorized("Invalid or expired access token.") from exc

    user = get_user_by_id(db, user_id)
    if user is None or not user.is_active:
        raise _unauthorized("User account not found or inactive.")
    return user


def get_gateway_client(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> Generator[PaymentGatewayClient, None, None]:
    """Yield the configured payment gateway client and unconditionally close it on exit."""
    if settings.gateway_mode == "mock":
        client: PaymentGatewayClient | None = getattr(request.app.state, "mock_gateway_client", None)
        if client is None:
            client = get_payment_gateway_client(settings)
            request.app.state.mock_gateway_client = client
    else:
        client = get_payment_gateway_client(settings)

    try:
        yield client
    finally:
        client.close()
