from __future__ import annotations

import secrets
import threading
from datetime import UTC, datetime
from decimal import Decimal
from types import TracebackType

from app.gateway.base import (
    GatewayCreatePaymentRequest,
    GatewayPaymentResponse,
    validate_gateway_payment_id,
    validate_payload_size,
)
from app.gateway.exceptions import (
    GatewayNotFoundError,
    GatewayValidationError,
)
from app.services.state_machine import InvalidStateTransitionError, resolve_action_transition


class MockJuntosSeFazGatewayClient:
    """In-memory mock gateway with contractual parity to the Juntos Se Faz staging API."""

    def __init__(self) -> None:
        self._payments: dict[str, GatewayPaymentResponse] = {}
        self._lock = threading.Lock()

    def __enter__(self) -> MockJuntosSeFazGatewayClient:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Release resources (no-op for the in-memory mock adapter)."""

    def create_payment(self, request: GatewayCreatePaymentRequest) -> GatewayPaymentResponse:
        """Simulate POST /payments with size, amount, and PIX code parity."""
        validate_payload_size(request.to_gateway_payload())

        if request.amount <= Decimal("0"):
            raise GatewayValidationError(
                message="Payment amount must be greater than zero.",
                status_code=422,
                gateway_error_code="invalid_amount",
            )

        payment_id = f"payments_{secrets.token_hex(12)}"
        pix_code = f"SIMULATED_PIX_NOT_PAYABLE_{payment_id}" if request.method == "pix" else None

        payment = GatewayPaymentResponse(
            id=payment_id,
            type="payments",
            status="pending",
            amount=request.amount,
            currency=request.currency,
            method=request.method,
            reference=request.reference,
            description=request.description,
            name=request.name,
            email=request.email,
            metadata=dict(request.metadata) if request.metadata is not None else None,
            pix_code=pix_code,
            environment="staging",
            simulated=True,
            created_at=datetime.now(UTC),
        )

        with self._lock:
            self._payments[payment_id] = payment

        return payment.model_copy(deep=True)

    def get_payment(self, payment_id: str) -> GatewayPaymentResponse:
        """Simulate GET /payments/{id}."""
        validated_id = validate_gateway_payment_id(payment_id)
        with self._lock:
            payment = self._payments.get(validated_id)
            if payment is None:
                raise GatewayNotFoundError(
                    message=f"Payment '{validated_id}' not found.",
                    status_code=404,
                    gateway_error_code="payment_not_found",
                )
            return payment.model_copy(deep=True)

    def _apply_action(
        self,
        payment_id: str,
        action: str,
        reason: str | None = None,
    ) -> GatewayPaymentResponse:
        validated_id = validate_gateway_payment_id(payment_id)
        body = {"reason": reason} if reason is not None else {}
        validate_payload_size(body)

        with self._lock:
            payment = self._payments.get(validated_id)
            if payment is None:
                raise GatewayNotFoundError(
                    message=f"Payment '{validated_id}' not found.",
                    status_code=404,
                    gateway_error_code="payment_not_found",
                )

            try:
                target_status = resolve_action_transition(payment.status, action)
            except InvalidStateTransitionError as exc:
                raise GatewayValidationError(
                    message=str(exc),
                    status_code=422,
                    gateway_error_code="invalid_status_transition",
                ) from exc

            updated = payment.model_copy(update={"status": target_status})
            self._payments[validated_id] = updated
            return updated.model_copy(deep=True)

    def approve_payment(self, payment_id: str, reason: str | None = None) -> GatewayPaymentResponse:
        """Simulate POST /payments/{id}/approve."""
        return self._apply_action(payment_id, "approve", reason=reason)

    def decline_payment(self, payment_id: str, reason: str | None = None) -> GatewayPaymentResponse:
        """Simulate POST /payments/{id}/decline."""
        return self._apply_action(payment_id, "decline", reason=reason)

    def cancel_payment(self, payment_id: str, reason: str | None = None) -> GatewayPaymentResponse:
        """Simulate POST /payments/{id}/cancel."""
        return self._apply_action(payment_id, "cancel", reason=reason)

    def refund_payment(self, payment_id: str, reason: str | None = None) -> GatewayPaymentResponse:
        """Simulate POST /payments/{id}/refund."""
        return self._apply_action(payment_id, "refund", reason=reason)
