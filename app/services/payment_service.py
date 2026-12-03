from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import Payment, PaymentEvent, PaymentStatus, User
from app.gateway.base import (
    GatewayCreatePaymentRequest,
    GatewayPaymentResponse,
    PaymentGatewayClient,
)
from app.gateway.exceptions import GatewayBadRequestError
from app.schemas.payment import PaymentCreateRequest, PaymentMethod
from app.services.state_machine import can_transition, resolve_action_transition

logger = logging.getLogger(__name__)


class PaymentNotFoundError(Exception):
    """Raised when a payment does not exist or does not belong to the requesting user."""


class IdempotencyConflictError(Exception):
    """Raised when an Idempotency-Key is reused with a divergent request payload."""


def _to_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _next_event_timestamp(session: Session, payment_id: uuid.UUID) -> datetime:
    """Return a UTC timestamp strictly greater than any existing event on the payment."""
    now = datetime.now(UTC)
    latest = session.scalar(select(func.max(PaymentEvent.created_at)).where(PaymentEvent.payment_id == payment_id))
    if latest is None:
        return now
    latest_utc = _to_utc(latest)
    if now <= latest_utc:
        return latest_utc + timedelta(microseconds=1)
    return now


def _canonical_create_payload(payload: PaymentCreateRequest) -> dict[str, Any]:
    return {
        "amount": f"{payload.amount:.2f}",
        "currency": payload.currency,
        "method": payload.method,
        "reference": payload.reference,
        "description": payload.description,
        "customer_name": payload.customer_name,
        "customer_email": payload.customer_email,
        "customer_document": payload.customer_document,
        "metadata": payload.metadata,
    }


def _canonical_existing_payload(payment: Payment) -> dict[str, Any]:
    gw = payment.gateway_response if isinstance(payment.gateway_response, dict) else {}
    return {
        "amount": f"{payment.amount:.2f}",
        "currency": payment.currency,
        "method": payment.payment_method,
        "reference": gw.get("reference") if isinstance(gw.get("reference"), str) else None,
        "description": payment.description,
        "customer_name": payment.customer_name,
        "customer_email": payment.customer_email,
        "customer_document": payment.customer_document,
        "metadata": gw.get("metadata") if isinstance(gw.get("metadata"), dict) else None,
    }


def _merge_gateway_response(
    existing: dict[str, Any] | None,
    incoming: GatewayPaymentResponse,
    *,
    reference: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    merged: dict[str, Any] = incoming.model_dump(mode="json")
    prev = existing if isinstance(existing, dict) else {}

    if merged.get("reference") is None:
        fallback_ref = reference if reference is not None else prev.get("reference")
        if isinstance(fallback_ref, str):
            merged["reference"] = fallback_ref

    if merged.get("metadata") is None:
        fallback_meta = metadata if metadata is not None else prev.get("metadata")
        if isinstance(fallback_meta, dict):
            merged["metadata"] = fallback_meta

    if merged.get("pix_code") is None and isinstance(prev.get("pix_code"), str):
        merged["pix_code"] = prev["pix_code"]

    return merged


def _get_owned_payment(
    session: Session,
    *,
    payment_id: uuid.UUID,
    user_id: uuid.UUID,
    for_update: bool = False,
) -> Payment:
    stmt = select(Payment).where(
        Payment.id == payment_id,
        Payment.user_id == user_id,
    )
    if for_update:
        stmt = stmt.with_for_update()

    payment = session.scalar(stmt)
    if payment is None:
        raise PaymentNotFoundError("Payment not found.")
    return payment


def create_payment(
    session: Session,
    *,
    current_user: User,
    payload: PaymentCreateRequest,
    idempotency_key: str | None,
    gateway_client: PaymentGatewayClient,
    settings: Settings,
) -> tuple[Payment, bool]:
    """Create a payment with user-scoped idempotency and initial audit event."""
    has_explicit_key = idempotency_key is not None
    resolved_key = idempotency_key if idempotency_key is not None else f"auto-{uuid.uuid4()}"

    if has_explicit_key:
        existing = session.scalar(
            select(Payment).where(
                Payment.user_id == current_user.id,
                Payment.idempotency_key == resolved_key,
            )
        )
        if existing is not None:
            if _canonical_existing_payload(existing) == _canonical_create_payload(payload):
                logger.info(
                    "Replaying idempotent payment creation",
                    extra={"payment_id": str(existing.id), "user_id": str(current_user.id)},
                )
                return existing, True
            raise IdempotencyConflictError("Idempotency-Key was already used with a different request payload.")

    gw_request = GatewayCreatePaymentRequest(
        amount=payload.amount,
        currency=payload.currency,
        method=payload.method,
        reference=payload.reference,
        description=payload.description,
        name=payload.customer_name,
        email=payload.customer_email,
        metadata=payload.metadata,
    )
    gw_response = gateway_client.create_payment(gw_request)

    try:
        initial_status = PaymentStatus(gw_response.status)
    except ValueError:
        initial_status = PaymentStatus.PENDING

    stored_gateway_response = _merge_gateway_response(
        None,
        gw_response,
        reference=payload.reference,
        metadata=payload.metadata,
    )

    payment = Payment(
        user_id=current_user.id,
        idempotency_key=resolved_key,
        external_id=gw_response.id,
        amount=payload.amount,
        currency=payload.currency,
        payment_method=payload.method,
        status=initial_status,
        description=payload.description,
        customer_name=payload.customer_name,
        customer_email=payload.customer_email,
        customer_document=payload.customer_document,
        gateway_mode=settings.gateway_mode,
        gateway_response=stored_gateway_response,
    )
    session.add(payment)

    try:
        session.flush()
        created_event = PaymentEvent(
            payment_id=payment.id,
            event_type="payment.created",
            previous_status=None,
            new_status=initial_status,
            payload={
                "source": "api",
                "external_id": gw_response.id,
                "gateway_mode": settings.gateway_mode,
                "method": payload.method,
                "amount": f"{payload.amount:.2f}",
                "currency": payload.currency,
            },
        )
        session.add(created_event)
        session.commit()
    except IntegrityError:
        session.rollback()
        concurrent = session.scalar(
            select(Payment).where(
                Payment.user_id == current_user.id,
                Payment.idempotency_key == resolved_key,
            )
        )
        if concurrent is not None:
            if _canonical_existing_payload(concurrent) == _canonical_create_payload(payload):
                logger.info(
                    "Resolved concurrent idempotent payment creation via replay",
                    extra={"payment_id": str(concurrent.id), "user_id": str(current_user.id)},
                )
                return concurrent, True
            raise IdempotencyConflictError(
                "Idempotency-Key was already used with a different request payload."
            ) from None
        raise

    session.refresh(payment)
    logger.info(
        "Payment created",
        extra={
            "payment_id": str(payment.id),
            "external_id": payment.external_id,
            "user_id": str(current_user.id),
            "method": payment.payment_method,
            "gateway_mode": payment.gateway_mode,
        },
    )
    return payment, False


def list_payments(
    session: Session,
    *,
    current_user: User,
    page: int = 1,
    page_size: int = 20,
    status_filter: PaymentStatus | None = None,
    method_filter: PaymentMethod | None = None,
    reference_filter: str | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
) -> tuple[list[Payment], int]:
    """List payments strictly scoped to the authenticated user with filters and pagination."""
    conditions: list[Any] = [Payment.user_id == current_user.id]

    if status_filter is not None:
        conditions.append(Payment.status == status_filter)
    if method_filter is not None:
        conditions.append(Payment.payment_method == method_filter)
    if reference_filter is not None:
        conditions.append(Payment.gateway_response["reference"].as_string() == reference_filter)
    if created_from is not None:
        conditions.append(Payment.created_at >= _to_utc(created_from))
    if created_to is not None:
        conditions.append(Payment.created_at <= _to_utc(created_to))

    total = int(session.scalar(select(func.count()).select_from(Payment).where(*conditions)) or 0)
    offset = (page - 1) * page_size
    stmt = (
        select(Payment)
        .where(*conditions)
        .order_by(Payment.created_at.desc(), Payment.id.desc())
        .offset(offset)
        .limit(page_size)
    )
    items = list(session.scalars(stmt))
    return items, total


def get_payment(
    session: Session,
    *,
    current_user: User,
    payment_id: uuid.UUID,
    sync: bool = False,
    gateway_client: PaymentGatewayClient | None = None,
) -> Payment:
    """Fetch a single owned payment, optionally reconciling forward transitions from the gateway."""
    payment = _get_owned_payment(session, payment_id=payment_id, user_id=current_user.id, for_update=sync)
    if not sync or payment.external_id is None or gateway_client is None:
        return payment

    gw_response = gateway_client.get_payment(payment.external_id)
    if gw_response.status == payment.status:
        return payment

    if can_transition(payment.status, gw_response.status):
        previous_status = payment.status
        target_status = PaymentStatus(gw_response.status)
        payment.status = target_status
        payment.gateway_response = _merge_gateway_response(payment.gateway_response, gw_response)
        sync_event = PaymentEvent(
            payment_id=payment.id,
            event_type=f"payment.{target_status}",
            previous_status=previous_status,
            new_status=target_status,
            payload={
                "source": "sync",
                "external_id": payment.external_id,
            },
            created_at=_next_event_timestamp(session, payment.id),
        )
        session.add(sync_event)
        session.commit()
        session.refresh(payment)
        logger.info(
            "Payment status synchronized from gateway",
            extra={
                "payment_id": str(payment.id),
                "previous_status": previous_status,
                "new_status": target_status,
            },
        )
        return payment

    logger.warning(
        "Ignored regressive or invalid status returned by gateway during sync",
        extra={
            "payment_id": str(payment.id),
            "local_status": payment.status,
            "gateway_status": gw_response.status,
        },
    )
    return payment


def list_payment_events(
    session: Session,
    *,
    current_user: User,
    payment_id: uuid.UUID,
) -> list[PaymentEvent]:
    """Return chronological audit events for an owned payment."""
    payment = _get_owned_payment(session, payment_id=payment_id, user_id=current_user.id)
    stmt = select(PaymentEvent).where(PaymentEvent.payment_id == payment.id).order_by(PaymentEvent.created_at.asc())
    return list(session.scalars(stmt))


def execute_payment_action(
    session: Session,
    *,
    current_user: User,
    payment_id: uuid.UUID,
    action: str,
    reason: str | None,
    gateway_client: PaymentGatewayClient,
) -> Payment:
    """Validate transition via state machine, call gateway, and persist updated state and event."""
    payment = _get_owned_payment(session, payment_id=payment_id, user_id=current_user.id, for_update=True)

    # Strictly enforce state machine BEFORE calling the external gateway.
    target_status = resolve_action_transition(payment.status, action)

    if payment.external_id is None:
        raise GatewayBadRequestError(
            message="Payment does not have an external gateway identifier.",
            status_code=400,
            gateway_error_code="missing_external_id",
        )

    if action == "approve":
        gw_response = gateway_client.approve_payment(payment.external_id, reason=reason)
    elif action == "decline":
        gw_response = gateway_client.decline_payment(payment.external_id, reason=reason)
    elif action == "cancel":
        gw_response = gateway_client.cancel_payment(payment.external_id, reason=reason)
    elif action == "refund":
        gw_response = gateway_client.refund_payment(payment.external_id, reason=reason)
    else:
        raise ValueError(f"Unsupported payment action: {action!r}")

    previous_status = payment.status
    payment.status = target_status
    payment.gateway_response = _merge_gateway_response(payment.gateway_response, gw_response)

    event_payload: dict[str, Any] = {
        "source": "api",
        "action": action,
        "external_id": payment.external_id,
    }
    if reason is not None:
        event_payload["reason"] = reason

    event = PaymentEvent(
        payment_id=payment.id,
        event_type=f"payment.{target_status}",
        previous_status=previous_status,
        new_status=target_status,
        payload=event_payload,
        created_at=_next_event_timestamp(session, payment.id),
    )
    session.add(event)
    session.commit()
    session.refresh(payment)

    logger.info(
        "Payment lifecycle action executed",
        extra={
            "payment_id": str(payment.id),
            "action": action,
            "previous_status": previous_status,
            "new_status": target_status,
            "user_id": str(current_user.id),
        },
    )
    return payment
