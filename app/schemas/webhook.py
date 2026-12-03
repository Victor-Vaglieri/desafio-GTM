from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

WebhookPaymentStatus = Literal["pending", "approved", "declined", "failed", "cancelled", "refunded"]
WebhookProcessingStatus = Literal["processed", "duplicate", "ignored"]


class WebhookPaymentPayload(BaseModel):
    """Inbound payment webhook payload signed with HMAC-SHA256."""

    model_config = ConfigDict(
        extra="ignore",
        json_schema_extra={
            "examples": [
                {
                    "event_id": "evt_20261203_0001",
                    "event_type": "payment.approved",
                    "gateway_payment_id": "payments_0123456789abcdef01234567",
                    "status": "approved",
                    "reason": "Settled by acquirer",
                }
            ]
        },
    )

    event_id: str = Field(
        ...,
        min_length=1,
        max_length=255,
        description="Unique external webhook event identifier used for deduplication.",
        examples=["evt_20261203_0001"],
    )
    event_type: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Webhook event type emitted by the gateway.",
        examples=["payment.approved"],
    )
    gateway_payment_id: str = Field(
        ...,
        min_length=1,
        max_length=255,
        description="External gateway payment identifier.",
        examples=["payments_0123456789abcdef01234567"],
    )
    status: WebhookPaymentStatus = Field(
        ...,
        description="Target payment status reported by the webhook.",
        examples=["approved"],
    )
    reason: str | None = Field(
        default=None,
        max_length=500,
        description="Optional business reason reported by the gateway.",
        examples=["Settled by acquirer"],
    )
    occurred_at: datetime | None = Field(
        default=None,
        description="Optional event timestamp emitted by the gateway.",
        examples=["2026-12-03T12:05:00Z"],
    )
    metadata: dict[str, Any] | None = Field(
        default=None,
        description="Optional additional gateway metadata.",
    )

    @field_validator("event_id", "event_type", "gateway_payment_id")
    @classmethod
    def _validate_non_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Field must not be blank.")
        return stripped

    @field_validator("status", mode="before")
    @classmethod
    def _normalize_status(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped if stripped else None


class WebhookResponse(BaseModel):
    """Outcome returned after authenticating and handling an inbound payment webhook."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "event_id": "evt_20261203_0001",
                    "status": "processed",
                    "processed": True,
                    "detail": "Payment status updated to 'approved'.",
                },
                {
                    "event_id": "evt_20261203_0001",
                    "status": "duplicate",
                    "processed": False,
                    "detail": "Webhook event was already received.",
                },
                {
                    "event_id": "evt_20261203_0002",
                    "status": "ignored",
                    "processed": False,
                    "detail": "Transition ignored by payment state machine.",
                },
            ]
        }
    )

    event_id: str = Field(..., examples=["evt_20261203_0001"])
    status: WebhookProcessingStatus = Field(..., examples=["processed"])
    processed: bool = Field(..., examples=[True])
    detail: str | None = Field(default=None, examples=["Payment status updated to 'approved'."])
