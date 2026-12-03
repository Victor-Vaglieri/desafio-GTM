from __future__ import annotations

import re
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.db.models import Payment, PaymentStatus
from app.schemas.auth import NormalizedEmail

PaymentMethod = Literal["pix", "card", "boleto"]

_CURRENCY_PATTERN = re.compile(r"^[A-Z]{3}$")
_MAX_AMOUNT = Decimal("9999999999.99")
_AMOUNT_QUANTIZER = Decimal("0.01")


class PaymentCreateRequest(BaseModel):
    """Payload to create a new payment through the configured gateway."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "amount": 199.90,
                    "currency": "BRL",
                    "method": "pix",
                    "reference": "order-2026-0001",
                    "description": "PIX checkout order #0001",
                    "customer_name": "Maria Souza",
                    "customer_email": "maria@example.com",
                    "customer_document": "12345678901",
                    "metadata": {"order_id": "order-2026-0001", "channel": "web"},
                }
            ]
        },
    )

    amount: Decimal = Field(
        ...,
        gt=Decimal("0"),
        le=_MAX_AMOUNT,
        description="Positive payment amount with up to 2 decimal places.",
        examples=[199.90],
    )
    currency: str = Field(
        default="BRL",
        min_length=3,
        max_length=3,
        description="ISO 4217 three-letter currency code.",
        examples=["BRL"],
    )
    method: PaymentMethod = Field(
        default="pix",
        description="Payment method: pix, card, or boleto.",
        examples=["pix"],
    )
    reference: str | None = Field(
        default=None,
        max_length=255,
        description="Optional merchant reference or order identifier.",
        examples=["order-2026-0001"],
    )
    description: str | None = Field(
        default=None,
        max_length=500,
        description="Optional human-readable description.",
        examples=["PIX checkout order #0001"],
    )
    customer_name: str | None = Field(
        default=None,
        max_length=255,
        description="Optional customer full name.",
        examples=["Maria Souza"],
    )
    customer_email: NormalizedEmail | None = Field(
        default=None,
        description="Optional customer email address.",
        examples=["maria@example.com"],
    )
    customer_document: str | None = Field(
        default=None,
        max_length=32,
        description="Optional customer tax document (CPF/CNPJ).",
        examples=["12345678901"],
    )
    metadata: dict[str, Any] | None = Field(
        default=None,
        description="Optional structured key-value metadata.",
        examples=[{"order_id": "order-2026-0001", "channel": "web"}],
    )

    @field_validator("amount")
    @classmethod
    def _validate_amount(cls, value: Decimal) -> Decimal:
        if not value.is_finite() or value <= Decimal("0"):
            raise ValueError("amount must be greater than zero.")
        exponent = value.normalize().as_tuple().exponent
        if isinstance(exponent, int) and exponent < -2:
            raise ValueError("amount must have at most 2 decimal places.")
        return value.quantize(_AMOUNT_QUANTIZER)

    @field_validator("currency", mode="before")
    @classmethod
    def _normalize_currency(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("currency")
    @classmethod
    def _validate_currency(cls, value: str) -> str:
        if _CURRENCY_PATTERN.fullmatch(value) is None:
            raise ValueError("currency must be a 3-letter ISO 4217 code.")
        return value

    @field_validator("method", mode="before")
    @classmethod
    def _normalize_method(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("reference", "description", "customer_name", "customer_document")
    @classmethod
    def _strip_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped if stripped else None


class PaymentActionRequest(BaseModel):
    """Optional request body for payment lifecycle transitions."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {"reason": "Risk verification completed"},
            ]
        },
    )

    reason: str | None = Field(
        default=None,
        max_length=500,
        description="Optional business reason recorded in the audit trail.",
        examples=["Risk verification completed"],
    )

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped if stripped else None


class PaymentResponse(BaseModel):
    """Public payment resource representation."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "id": "550e8400-e29b-41d4-a716-446655440000",
                    "external_id": "payments_0123456789abcdef01234567",
                    "status": "pending",
                    "amount": "199.90",
                    "currency": "BRL",
                    "method": "pix",
                    "reference": "order-2026-0001",
                    "description": "PIX checkout order #0001",
                    "customer_name": "Maria Souza",
                    "customer_email": "maria@example.com",
                    "customer_document": "12345678901",
                    "metadata": {"order_id": "order-2026-0001", "channel": "web"},
                    "pix_code": "SIMULATED_PIX_NOT_PAYABLE_payments_0123456789abcdef01234567",
                    "gateway_mode": "mock",
                    "created_at": "2026-12-03T12:00:00Z",
                    "updated_at": "2026-12-03T12:00:00Z",
                }
            ]
        },
    )

    id: uuid.UUID = Field(..., examples=["550e8400-e29b-41d4-a716-446655440000"])
    external_id: str | None = Field(default=None, examples=["payments_0123456789abcdef01234567"])
    status: PaymentStatus = Field(..., examples=[PaymentStatus.PENDING])
    amount: Decimal = Field(..., examples=["199.90"])
    currency: str = Field(..., examples=["BRL"])
    method: str = Field(..., examples=["pix"])
    reference: str | None = Field(default=None, examples=["order-2026-0001"])
    description: str | None = Field(default=None, examples=["PIX checkout order #0001"])
    customer_name: str | None = Field(default=None, examples=["Maria Souza"])
    customer_email: str | None = Field(default=None, examples=["maria@example.com"])
    customer_document: str | None = Field(default=None, examples=["12345678901"])
    metadata: dict[str, Any] | None = Field(default=None, examples=[{"order_id": "order-2026-0001"}])
    pix_code: str | None = Field(
        default=None,
        examples=["SIMULATED_PIX_NOT_PAYABLE_payments_0123456789abcdef01234567"],
    )
    gateway_mode: str = Field(..., examples=["mock"])
    created_at: datetime = Field(..., examples=["2026-12-03T12:00:00Z"])
    updated_at: datetime = Field(..., examples=["2026-12-03T12:00:00Z"])

    @classmethod
    def from_payment(cls, payment: Payment) -> PaymentResponse:
        """Build a PaymentResponse from a persisted SQLAlchemy Payment model."""
        gw = payment.gateway_response if isinstance(payment.gateway_response, dict) else {}
        reference = gw.get("reference") if isinstance(gw.get("reference"), str) else None
        metadata = gw.get("metadata") if isinstance(gw.get("metadata"), dict) else None
        pix_code = gw.get("pix_code") if isinstance(gw.get("pix_code"), str) else None

        return cls(
            id=payment.id,
            external_id=payment.external_id,
            status=PaymentStatus(payment.status),
            amount=payment.amount.quantize(_AMOUNT_QUANTIZER),
            currency=payment.currency,
            method=payment.payment_method,
            reference=reference,
            description=payment.description,
            customer_name=payment.customer_name,
            customer_email=payment.customer_email,
            customer_document=payment.customer_document,
            metadata=metadata,
            pix_code=pix_code,
            gateway_mode=payment.gateway_mode,
            created_at=payment.created_at,
            updated_at=payment.updated_at,
        )


class PaymentListResponse(BaseModel):
    """Paginated list of payments owned by the authenticated user."""

    items: list[PaymentResponse]
    total: int = Field(..., ge=0, examples=[1])
    page: int = Field(..., ge=1, examples=[1])
    page_size: int = Field(..., ge=1, examples=[20])
    total_pages: int = Field(..., ge=0, examples=[1])


class PaymentEventResponse(BaseModel):
    """Immutable audit trail entry for a payment lifecycle event."""

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "examples": [
                {
                    "id": "660e8400-e29b-41d4-a716-446655440001",
                    "payment_id": "550e8400-e29b-41d4-a716-446655440000",
                    "event_type": "payment.approved",
                    "previous_status": "pending",
                    "new_status": "approved",
                    "payload": {"source": "api", "action": "approve", "reason": "Risk verification completed"},
                    "created_at": "2026-12-03T12:05:00Z",
                }
            ]
        },
    )

    id: uuid.UUID = Field(..., examples=["660e8400-e29b-41d4-a716-446655440001"])
    payment_id: uuid.UUID = Field(..., examples=["550e8400-e29b-41d4-a716-446655440000"])
    event_type: str = Field(..., examples=["payment.approved"])
    previous_status: str | None = Field(default=None, examples=["pending"])
    new_status: str | None = Field(default=None, examples=["approved"])
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(..., examples=["2026-12-03T12:05:00Z"])
