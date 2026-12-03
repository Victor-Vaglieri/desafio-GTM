from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.schemas.webhook import WebhookPaymentPayload, WebhookResponse
from app.services.webhook_service import (
    MAX_WEBHOOK_PAYLOAD_BYTES,
    process_payment_webhook,
    verify_webhook_signature,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhooks", tags=["Webhooks"])


async def _read_bounded_body(request: Request, max_bytes: int = MAX_WEBHOOK_PAYLOAD_BYTES) -> bytes:
    """Read raw request bytes while strictly enforcing the maximum webhook body size."""
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > max_bytes:
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail=f"Webhook payload exceeds maximum allowed size of {max_bytes} bytes.",
                )
        except ValueError:
            pass

    chunks: list[bytes] = []
    total_bytes = 0
    async for chunk in request.stream():
        total_bytes += len(chunk)
        if total_bytes > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"Webhook payload exceeds maximum allowed size of {max_bytes} bytes.",
            )
        chunks.append(chunk)
    return b"".join(chunks)


@router.post(
    "/payments",
    response_model=WebhookResponse,
    status_code=status.HTTP_200_OK,
    summary="Receive signed payment status webhook",
    responses={
        200: {
            "model": WebhookResponse,
            "description": "Webhook authenticated and processed, deduplicated, or safely ignored.",
        },
        400: {"description": "Malformed JSON webhook body."},
        401: {"description": "Missing or invalid HMAC-SHA256 webhook signature."},
        413: {"description": "Webhook payload exceeds the 32 KB limit."},
        422: {"description": "Validation error in webhook payload schema."},
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": WebhookPaymentPayload.model_json_schema(),
                }
            },
        }
    },
)
async def receive_payment_webhook(
    request: Request,
    x_webhook_signature: str | None = Header(
        default=None,
        alias="X-Webhook-Signature",
        description="HMAC-SHA256 digest of the raw request body using WEBHOOK_SECRET ('sha256=<hex>' or '<hex>').",
    ),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> WebhookResponse:
    """Authenticate an inbound payment webhook via HMAC-SHA256 and apply idempotent state transitions."""
    raw_body = await _read_bounded_body(request, max_bytes=MAX_WEBHOOK_PAYLOAD_BYTES)

    if not verify_webhook_signature(raw_body, x_webhook_signature, settings.webhook_secret):
        logger.warning("Rejected payment webhook due to invalid or missing HMAC signature")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing webhook signature.",
        )

    try:
        decoded_body = raw_body.decode("utf-8")
        raw_json: Any = json.loads(decoded_body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook body must be valid UTF-8 JSON.",
        ) from exc

    if not isinstance(raw_json, dict):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Webhook payload must be a JSON object.",
        )

    try:
        parsed_payload = WebhookPaymentPayload.model_validate(raw_json)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=exc.errors(),
        ) from exc

    return process_payment_webhook(
        db,
        payload=parsed_payload,
        raw_payload=raw_json,
    )
