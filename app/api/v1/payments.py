from __future__ import annotations

import logging
import math
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from app.api.v1.deps import get_current_user, get_gateway_client
from app.core.config import Settings, get_settings
from app.core.logging import redact_string
from app.db.models import PaymentStatus, User
from app.db.session import get_db
from app.gateway.base import PaymentGatewayClient
from app.gateway.exceptions import (
    GatewayBadRequestError,
    GatewayError,
    GatewayPayloadTooLargeError,
    GatewayRateLimitError,
    GatewayTimeoutError,
    GatewayUnavailableError,
    GatewayValidationError,
)
from app.schemas.payment import (
    PaymentActionRequest,
    PaymentCreateRequest,
    PaymentEventResponse,
    PaymentListResponse,
    PaymentMethod,
    PaymentResponse,
)
from app.services.payment_service import (
    IdempotencyConflictError,
    PaymentNotFoundError,
    create_payment,
    execute_payment_action,
    get_payment,
    list_payment_events,
    list_payments,
)
from app.services.state_machine import InvalidStateTransitionError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/payments", tags=["Payments"])

_ACTION_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {"model": PaymentResponse, "description": "Payment transitioned successfully."},
    401: {"description": "Missing, invalid, or expired Bearer token."},
    404: {"description": "Payment not found."},
    409: {"description": "Requested transition violates the payment state machine."},
    422: {"description": "Validation error in request payload or upstream gateway validation failure."},
    429: {"description": "Payment gateway rate limit exceeded."},
    502: {"description": "Upstream payment gateway error."},
    503: {"description": "Payment gateway temporarily unavailable."},
    504: {"description": "Payment gateway request timed out."},
}


def _map_gateway_error(exc: GatewayError) -> HTTPException:
    logger.warning(
        "Mapping gateway error to HTTP response",
        extra={
            "error_type": type(exc).__name__,
            "gateway_status_code": exc.status_code,
            "gateway_error_code": exc.gateway_error_code,
        },
    )

    if isinstance(exc, GatewayBadRequestError):
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=redact_string(exc.message) or "Invalid payment gateway request.",
        )
    if isinstance(exc, GatewayPayloadTooLargeError):
        return HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Payment request payload exceeds the maximum allowed size.",
        )
    if isinstance(exc, GatewayValidationError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=redact_string(exc.message) or "Payment gateway rejected the payment parameters.",
        )
    if isinstance(exc, GatewayRateLimitError):
        return HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Payment gateway rate limit exceeded. Please retry later.",
        )
    if isinstance(exc, GatewayUnavailableError):
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Payment gateway is temporarily unavailable.",
        )
    if isinstance(exc, GatewayTimeoutError):
        return HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Payment gateway request timed out.",
        )

    return HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail="Upstream payment gateway error.",
    )


def _handle_lifecycle_action(
    *,
    action: str,
    payment_id: uuid.UUID,
    payload: PaymentActionRequest | None,
    db: Session,
    current_user: User,
    gateway_client: PaymentGatewayClient,
) -> PaymentResponse:
    reason = payload.reason if payload is not None else None
    try:
        payment = execute_payment_action(
            db,
            current_user=current_user,
            payment_id=payment_id,
            action=action,
            reason=reason,
            gateway_client=gateway_client,
        )
    except PaymentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Payment not found.",
        ) from exc
    except InvalidStateTransitionError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": str(exc),
                "current_status": exc.current_status,
                "target_status": exc.target_status,
                "allowed_targets": sorted(exc.allowed_targets),
            },
        ) from exc
    except GatewayError as exc:
        raise _map_gateway_error(exc) from exc

    return PaymentResponse.from_payment(payment)


@router.post(
    "",
    response_model=PaymentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new payment",
    responses={
        200: {
            "model": PaymentResponse,
            "description": "Idempotent replay of an existing payment (sets X-Idempotency-Replayed: true).",
        },
        201: {"model": PaymentResponse, "description": "Payment created successfully."},
        400: {"description": "Malformed request rejected by gateway."},
        401: {"description": "Missing, invalid, or expired Bearer token."},
        409: {"description": "Idempotency-Key reused with a different request payload."},
        413: {"description": "Payload exceeds maximum gateway size (32 KB)."},
        422: {"description": "Validation error in payment payload."},
        429: {"description": "Payment gateway rate limit exceeded."},
        502: {"description": "Upstream payment gateway error."},
        503: {"description": "Payment gateway temporarily unavailable."},
        504: {"description": "Payment gateway request timed out."},
    },
)
def create_payment_endpoint(
    payload: PaymentCreateRequest,
    response: Response,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        max_length=255,
        description="Optional client-supplied idempotency key scoped to the authenticated user.",
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    gateway_client: PaymentGatewayClient = Depends(get_gateway_client),
    settings: Settings = Depends(get_settings),
) -> PaymentResponse:
    """Create a payment via the configured gateway with user-scoped idempotency protection."""
    normalized_key: str | None = None
    if idempotency_key is not None:
        normalized_key = idempotency_key.strip()
        if not normalized_key:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Idempotency-Key header must not be blank.",
            )

    try:
        payment, replayed = create_payment(
            db,
            current_user=current_user,
            payload=payload,
            idempotency_key=normalized_key,
            gateway_client=gateway_client,
            settings=settings,
        )
    except IdempotencyConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except GatewayError as exc:
        raise _map_gateway_error(exc) from exc

    if replayed:
        response.status_code = status.HTTP_200_OK
        response.headers["X-Idempotency-Replayed"] = "true"

    return PaymentResponse.from_payment(payment)


@router.get(
    "",
    response_model=PaymentListResponse,
    status_code=status.HTTP_200_OK,
    summary="List authenticated user payments",
    responses={
        401: {"description": "Missing, invalid, or expired Bearer token."},
        422: {"description": "Invalid pagination or filter parameters."},
    },
)
def list_payments_endpoint(
    page: int = Query(default=1, ge=1, description="Page number (1-indexed)."),
    page_size: int = Query(default=20, ge=1, le=100, description="Number of items per page (1-100)."),
    status_filter: PaymentStatus | None = Query(
        default=None,
        alias="status",
        description="Filter by canonical payment status.",
    ),
    method: PaymentMethod | None = Query(
        default=None,
        description="Filter by payment method (pix, card, or boleto).",
    ),
    reference: str | None = Query(
        default=None,
        max_length=255,
        description="Filter by exact merchant reference.",
    ),
    created_from: datetime | None = Query(
        default=None,
        description="Filter payments created at or after this ISO-8601 timestamp.",
    ),
    created_to: datetime | None = Query(
        default=None,
        description="Filter payments created at or before this ISO-8601 timestamp.",
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PaymentListResponse:
    """Return a paginated, filtered list of payments owned by the authenticated user."""
    items, total = list_payments(
        db,
        current_user=current_user,
        page=page,
        page_size=page_size,
        status_filter=status_filter,
        method_filter=method,
        reference_filter=reference.strip() if reference is not None and reference.strip() else None,
        created_from=created_from,
        created_to=created_to,
    )
    total_pages = math.ceil(total / page_size) if total > 0 else 0
    return PaymentListResponse(
        items=[PaymentResponse.from_payment(payment) for payment in items],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


@router.get(
    "/{payment_id}",
    response_model=PaymentResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve payment details",
    responses={
        401: {"description": "Missing, invalid, or expired Bearer token."},
        404: {"description": "Payment not found."},
        502: {"description": "Upstream payment gateway error during sync."},
        503: {"description": "Payment gateway temporarily unavailable during sync."},
        504: {"description": "Payment gateway request timed out during sync."},
    },
)
def get_payment_endpoint(
    payment_id: uuid.UUID,
    sync: bool = Query(
        default=False,
        description="When true, fetches the latest status from the gateway and applies valid forward transitions.",
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    gateway_client: PaymentGatewayClient = Depends(get_gateway_client),
) -> PaymentResponse:
    """Return details for a single payment owned by the authenticated user."""
    try:
        payment = get_payment(
            db,
            current_user=current_user,
            payment_id=payment_id,
            sync=sync,
            gateway_client=gateway_client if sync else None,
        )
    except PaymentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Payment not found.",
        ) from exc
    except GatewayError as exc:
        raise _map_gateway_error(exc) from exc

    return PaymentResponse.from_payment(payment)


@router.get(
    "/{payment_id}/events",
    response_model=list[PaymentEventResponse],
    status_code=status.HTTP_200_OK,
    summary="List payment audit trail events",
    responses={
        401: {"description": "Missing, invalid, or expired Bearer token."},
        404: {"description": "Payment not found."},
    },
)
def list_payment_events_endpoint(
    payment_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[PaymentEventResponse]:
    """Return the chronological lifecycle audit trail for a payment owned by the authenticated user."""
    try:
        events = list_payment_events(
            db,
            current_user=current_user,
            payment_id=payment_id,
        )
    except PaymentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Payment not found.",
        ) from exc

    return [PaymentEventResponse.model_validate(event) for event in events]


@router.post(
    "/{payment_id}/approve",
    response_model=PaymentResponse,
    status_code=status.HTTP_200_OK,
    summary="Approve a pending payment",
    responses=_ACTION_RESPONSES,
)
def approve_payment_endpoint(
    payment_id: uuid.UUID,
    payload: PaymentActionRequest | None = Body(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    gateway_client: PaymentGatewayClient = Depends(get_gateway_client),
) -> PaymentResponse:
    """Transition a pending payment to approved through the configured gateway."""
    return _handle_lifecycle_action(
        action="approve",
        payment_id=payment_id,
        payload=payload,
        db=db,
        current_user=current_user,
        gateway_client=gateway_client,
    )


@router.post(
    "/{payment_id}/decline",
    response_model=PaymentResponse,
    status_code=status.HTTP_200_OK,
    summary="Decline a pending payment",
    responses=_ACTION_RESPONSES,
)
def decline_payment_endpoint(
    payment_id: uuid.UUID,
    payload: PaymentActionRequest | None = Body(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    gateway_client: PaymentGatewayClient = Depends(get_gateway_client),
) -> PaymentResponse:
    """Transition a pending payment to declined through the configured gateway."""
    return _handle_lifecycle_action(
        action="decline",
        payment_id=payment_id,
        payload=payload,
        db=db,
        current_user=current_user,
        gateway_client=gateway_client,
    )


@router.post(
    "/{payment_id}/cancel",
    response_model=PaymentResponse,
    status_code=status.HTTP_200_OK,
    summary="Cancel a pending payment",
    responses=_ACTION_RESPONSES,
)
def cancel_payment_endpoint(
    payment_id: uuid.UUID,
    payload: PaymentActionRequest | None = Body(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    gateway_client: PaymentGatewayClient = Depends(get_gateway_client),
) -> PaymentResponse:
    """Transition a pending payment to cancelled through the configured gateway."""
    return _handle_lifecycle_action(
        action="cancel",
        payment_id=payment_id,
        payload=payload,
        db=db,
        current_user=current_user,
        gateway_client=gateway_client,
    )


@router.post(
    "/{payment_id}/refund",
    response_model=PaymentResponse,
    status_code=status.HTTP_200_OK,
    summary="Refund an approved payment",
    responses=_ACTION_RESPONSES,
)
def refund_payment_endpoint(
    payment_id: uuid.UUID,
    payload: PaymentActionRequest | None = Body(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    gateway_client: PaymentGatewayClient = Depends(get_gateway_client),
) -> PaymentResponse:
    """Transition an approved payment to refunded through the configured gateway."""
    return _handle_lifecycle_action(
        action="refund",
        payment_id=payment_id,
        payload=payload,
        db=db,
        current_user=current_user,
        gateway_client=gateway_client,
    )
