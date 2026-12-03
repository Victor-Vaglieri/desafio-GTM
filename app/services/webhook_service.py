from __future__ import annotations

import hashlib
import hmac
import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Payment, PaymentEvent, PaymentStatus, WebhookEvent
from app.schemas.webhook import WebhookPaymentPayload, WebhookResponse
from app.services.payment_service import _next_event_timestamp
from app.services.state_machine import can_transition

logger = logging.getLogger(__name__)

MAX_WEBHOOK_PAYLOAD_BYTES: int = 32 * 1024
_WEBHOOK_PROVIDER = "juntos_se_faz"
_SHA256_PREFIX = "sha256="
_HEX_DIGEST_LENGTH = 64


def verify_webhook_signature(
    raw_body: bytes,
    signature_header: str | None,
    secret: str,
) -> bool:
    """Verify an HMAC-SHA256 webhook signature over raw body bytes using constant-time comparison.

    Fails closed when the configured secret or signature header is empty or malformed.
    Accepts both 'sha256=<hex>' and raw '<hex>' digest formats.
    """
    cleaned_secret = secret.strip()
    if not cleaned_secret or not signature_header:
        return False

    candidate = signature_header.strip()
    if not candidate:
        return False

    if candidate.lower().startswith(_SHA256_PREFIX):
        candidate = candidate[len(_SHA256_PREFIX) :].strip()

    if len(candidate) != _HEX_DIGEST_LENGTH:
        return False

    try:
        bytes.fromhex(candidate)
    except ValueError:
        return False

    expected = hmac.new(
        cleaned_secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(candidate.lower(), expected.lower())


def _duplicate_response(event_id: str) -> WebhookResponse:
    return WebhookResponse(
        event_id=event_id,
        status="duplicate",
        processed=False,
        detail="Webhook event was already received.",
    )


def process_payment_webhook(
    session: Session,
    *,
    payload: WebhookPaymentPayload,
    raw_payload: dict[str, Any],
) -> WebhookResponse:
    """Process an authenticated payment webhook with atomic deduplication and state machine checks."""
    existing = session.scalar(select(WebhookEvent).where(WebhookEvent.external_event_id == payload.event_id))
    if existing is not None:
        logger.info("Duplicate webhook event received", extra={"event_id": payload.event_id})
        return _duplicate_response(payload.event_id)

    payment = session.scalar(select(Payment).where(Payment.external_id == payload.gateway_payment_id).with_for_update())

    if payment is None:
        webhook_event = WebhookEvent(
            provider=_WEBHOOK_PROVIDER,
            external_event_id=payload.event_id,
            event_type=payload.event_type,
            payment_id=None,
            signature_valid=True,
            processed=False,
            payload=raw_payload,
            processed_at=None,
        )
        session.add(webhook_event)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            return _duplicate_response(payload.event_id)

        logger.warning(
            "Webhook ignored because referenced payment was not found",
            extra={
                "event_id": payload.event_id,
                "gateway_payment_id": payload.gateway_payment_id,
            },
        )
        return WebhookResponse(
            event_id=payload.event_id,
            status="ignored",
            processed=False,
            detail="Referenced payment was not found.",
        )

    target_status = PaymentStatus(payload.status)
    if not can_transition(payment.status, target_status):
        webhook_event = WebhookEvent(
            provider=_WEBHOOK_PROVIDER,
            external_event_id=payload.event_id,
            event_type=payload.event_type,
            payment_id=payment.id,
            signature_valid=True,
            processed=False,
            payload=raw_payload,
            processed_at=None,
        )
        session.add(webhook_event)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            return _duplicate_response(payload.event_id)

        logger.info(
            "Webhook ignored due to invalid or out-of-order state transition",
            extra={
                "event_id": payload.event_id,
                "payment_id": str(payment.id),
                "current_status": payment.status,
                "target_status": target_status,
            },
        )
        return WebhookResponse(
            event_id=payload.event_id,
            status="ignored",
            processed=False,
            detail=f"Transition from '{payment.status}' to '{target_status}' ignored by state machine.",
        )

    now = datetime.now(UTC)
    webhook_event = WebhookEvent(
        provider=_WEBHOOK_PROVIDER,
        external_event_id=payload.event_id,
        event_type=payload.event_type,
        payment_id=payment.id,
        signature_valid=True,
        processed=True,
        payload=raw_payload,
        processed_at=now,
    )
    session.add(webhook_event)

    try:
        # Claim unique external_event_id atomically before mutating payment state.
        session.flush()
        previous_status = payment.status
        payment.status = target_status

        event_payload: dict[str, Any] = {
            "source": "webhook",
            "event_id": payload.event_id,
            "gateway_payment_id": payload.gateway_payment_id,
        }
        if payload.reason is not None:
            event_payload["reason"] = payload.reason

        payment_event = PaymentEvent(
            payment_id=payment.id,
            event_type=payload.event_type,
            previous_status=previous_status,
            new_status=target_status,
            payload=event_payload,
            created_at=_next_event_timestamp(session, payment.id),
        )
        session.add(payment_event)
        session.commit()
    except IntegrityError:
        session.rollback()
        logger.info(
            "Concurrent duplicate webhook event resolved via unique constraint",
            extra={"event_id": payload.event_id},
        )
        return _duplicate_response(payload.event_id)

    logger.info(
        "Webhook processed and payment status updated",
        extra={
            "event_id": payload.event_id,
            "payment_id": str(payment.id),
            "previous_status": previous_status,
            "new_status": target_status,
        },
    )
    return WebhookResponse(
        event_id=payload.event_id,
        status="processed",
        processed=True,
        detail=f"Payment status updated to '{target_status}'.",
    )
