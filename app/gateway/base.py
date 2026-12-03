from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict

from app.gateway.exceptions import GatewayBadRequestError, GatewayPayloadTooLargeError

MAX_GATEWAY_PAYLOAD_BYTES: int = 32 * 1024
_GATEWAY_PAYMENT_ID_PATTERN = re.compile(r"\A[A-Za-z0-9_-]{1,128}\Z")


def validate_gateway_payment_id(payment_id: str) -> str:
    """Validate that a gateway payment identifier is safe for URL path interpolation."""
    if not isinstance(payment_id, str) or _GATEWAY_PAYMENT_ID_PATTERN.fullmatch(payment_id) is None:
        raise GatewayBadRequestError(
            message="Invalid gateway payment ID: must match ^[A-Za-z0-9_-]{1,128}$.",
            status_code=400,
            gateway_error_code="invalid_payment_id",
        )
    return payment_id


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def validate_payload_size(payload: Mapping[str, Any] | bytes | str) -> bytes:
    """Serialize a gateway payload to compact UTF-8 JSON and enforce the 32 KB size limit."""
    if isinstance(payload, bytes):
        encoded = payload
    elif isinstance(payload, str):
        encoded = payload.encode("utf-8")
    else:
        encoded = json.dumps(
            payload,
            separators=(",", ":"),
            ensure_ascii=False,
            default=_json_default,
        ).encode("utf-8")

    if len(encoded) > MAX_GATEWAY_PAYLOAD_BYTES:
        raise GatewayPayloadTooLargeError(
            message=(
                f"Gateway request payload size ({len(encoded)} bytes) exceeds "
                f"maximum limit of {MAX_GATEWAY_PAYLOAD_BYTES} bytes."
            ),
            status_code=413,
            gateway_error_code="request_error",
        )
    return encoded


class GatewayCreatePaymentRequest(BaseModel):
    """Input payload for creating a payment in the gateway."""

    model_config = ConfigDict(extra="forbid")

    amount: Decimal
    currency: str = "BRL"
    method: str = "pix"
    reference: str | None = None
    description: str | None = None
    name: str | None = None
    email: str | None = None
    metadata: dict[str, Any] | None = None

    def to_gateway_payload(self) -> dict[str, Any]:
        """Convert the request to the JSON payload expected by the gateway API."""
        payload: dict[str, Any] = {
            "amount": float(self.amount),
            "currency": self.currency,
            "method": self.method,
        }
        if self.reference is not None:
            payload["reference"] = self.reference
        if self.description is not None:
            payload["description"] = self.description
        if self.name is not None:
            payload["name"] = self.name
        if self.email is not None:
            payload["email"] = self.email
        if self.metadata is not None:
            payload["metadata"] = self.metadata
        return payload


class GatewayPaymentResponse(BaseModel):
    """Normalized payment resource returned by the gateway."""

    model_config = ConfigDict(extra="ignore")

    id: str
    type: str = "payments"
    status: str
    amount: Decimal
    currency: str = "BRL"
    method: str
    reference: str | None = None
    description: str | None = None
    name: str | None = None
    email: str | None = None
    metadata: dict[str, Any] | None = None
    pix_code: str | None = None
    environment: str = "staging"
    simulated: bool = True
    created_at: datetime | None = None


@runtime_checkable
class PaymentGatewayClient(Protocol):
    """Contract implemented by all payment gateway adapters."""

    def create_payment(self, request: GatewayCreatePaymentRequest) -> GatewayPaymentResponse:
        """Create a new payment in the gateway."""
        ...

    def get_payment(self, payment_id: str) -> GatewayPaymentResponse:
        """Fetch an existing payment by its external gateway identifier."""
        ...

    def approve_payment(self, payment_id: str, reason: str | None = None) -> GatewayPaymentResponse:
        """Approve a pending payment."""
        ...

    def decline_payment(self, payment_id: str, reason: str | None = None) -> GatewayPaymentResponse:
        """Decline a pending payment."""
        ...

    def cancel_payment(self, payment_id: str, reason: str | None = None) -> GatewayPaymentResponse:
        """Cancel a pending payment."""
        ...

    def refund_payment(self, payment_id: str, reason: str | None = None) -> GatewayPaymentResponse:
        """Refund an approved payment."""
        ...

    def close(self) -> None:
        """Release any underlying transport resources."""
        ...
