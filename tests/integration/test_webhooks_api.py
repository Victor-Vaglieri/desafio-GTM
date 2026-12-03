from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import uuid
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _sign_body(raw_body: bytes, secret: str, *, include_prefix: bool = True) -> str:
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"sha256={digest}" if include_prefix else digest


def _ephemeral_password() -> str:
    return f"Tmp-{secrets.token_urlsafe(12)}!9"


def _create_payment(
    client: Any,
    *,
    email: str,
    amount: float = 150.00,
    method: str = "pix",
) -> tuple[str, dict[str, Any]]:
    password = _ephemeral_password()
    reg_resp = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": "Webhook Test User"},
    )
    assert reg_resp.status_code == 201, reg_resp.text

    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login_resp.status_code == 200, login_resp.text
    token = str(login_resp.json()["access_token"])

    create_resp = client.post(
        "/api/v1/payments",
        json={"amount": amount, "method": method, "reference": f"wh-ref-{uuid.uuid4().hex[:6]}"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert create_resp.status_code == 201, create_resp.text
    return token, dict(create_resp.json())


def _post_raw_webhook(
    client: Any,
    raw_body: bytes,
    *,
    signature: str | None = None,
) -> Any:
    headers = {"Content-Type": "application/json"}
    if signature is not None:
        headers["X-Webhook-Signature"] = signature
    return client.post("/api/v1/webhooks/payments", content=raw_body, headers=headers)


# ---------------------------------------------------------------------------
# HMAC-SHA256 Authentication & 32 KB Payload Guard
# ---------------------------------------------------------------------------


def test_webhook_rejects_missing_signature_with_401_and_no_side_effects(
    client: Any,
    db_session: Session,
) -> None:
    from app.db.models import Payment, PaymentStatus, WebhookEvent

    _token, payment = _create_payment(client, email="wh-missing-sig@example.com")
    raw_body = json.dumps(
        {
            "event_id": "evt_missing_sig_001",
            "event_type": "payment.approved",
            "gateway_payment_id": payment["external_id"],
            "status": "approved",
        }
    ).encode("utf-8")

    response = _post_raw_webhook(client, raw_body, signature=None)
    assert response.status_code == 401, response.text

    db_session.expire_all()
    db_payment = db_session.get(Payment, uuid.UUID(str(payment["id"])))
    assert db_payment is not None
    assert db_payment.status == PaymentStatus.PENDING
    assert db_session.scalar(select(func.count()).select_from(WebhookEvent)) == 0


@pytest.mark.parametrize(
    "bad_signature_kind",
    [
        "wrong_secret",
        "tampered_body",
        "malformed_hex",
        "empty_header",
    ],
)
def test_webhook_rejects_invalid_signature_with_401_and_no_side_effects(
    client: Any,
    db_session: Session,
    test_settings: Any,
    bad_signature_kind: str,
) -> None:
    from app.db.models import Payment, PaymentStatus, WebhookEvent

    _token, payment = _create_payment(client, email=f"wh-bad-{bad_signature_kind}@example.com")
    payload = {
        "event_id": f"evt_bad_{bad_signature_kind}",
        "event_type": "payment.approved",
        "gateway_payment_id": payment["external_id"],
        "status": "approved",
    }
    raw_body = json.dumps(payload).encode("utf-8")

    if bad_signature_kind == "wrong_secret":
        signature = _sign_body(raw_body, f"wrong-{secrets.token_urlsafe(24)}")
    elif bad_signature_kind == "tampered_body":
        signature = _sign_body(raw_body, test_settings.webhook_secret)
        payload["status"] = "cancelled"
        raw_body = json.dumps(payload).encode("utf-8")
    elif bad_signature_kind == "malformed_hex":
        signature = "sha256=not-valid-hex-digest"
    else:
        signature = ""

    response = _post_raw_webhook(client, raw_body, signature=signature)
    assert response.status_code == 401, response.text

    db_session.expire_all()
    db_payment = db_session.get(Payment, uuid.UUID(str(payment["id"])))
    assert db_payment is not None
    assert db_payment.status == PaymentStatus.PENDING
    assert db_session.scalar(select(func.count()).select_from(WebhookEvent)) == 0


def test_webhook_verifies_hmac_over_raw_bytes_and_accepts_prefixed_and_raw_hex(
    client: Any,
    test_settings: Any,
) -> None:
    _token_a, payment_a = _create_payment(client, email="wh-raw-prefixed@example.com")
    _token_b, payment_b = _create_payment(client, email="wh-raw-hex@example.com")

    # Pretty-printed body signed over exact raw bytes with 'sha256=<hex>'
    payload_a = {
        "event_id": "evt_raw_bytes_prefixed",
        "event_type": "payment.approved",
        "gateway_payment_id": payment_a["external_id"],
        "status": "approved",
    }
    pretty_bytes_a = json.dumps(payload_a, indent=4).encode("utf-8")
    compact_bytes_a = json.dumps(payload_a, separators=(",", ":")).encode("utf-8")

    # Signature calculated over compact JSON MUST fail when pretty-printed bytes are sent
    mismatched_sig = _sign_body(compact_bytes_a, test_settings.webhook_secret, include_prefix=True)
    mismatched_resp = _post_raw_webhook(client, pretty_bytes_a, signature=mismatched_sig)
    assert mismatched_resp.status_code == 401, mismatched_resp.text

    # Signature calculated over the exact raw bytes sent MUST succeed
    valid_prefixed_sig = _sign_body(pretty_bytes_a, test_settings.webhook_secret, include_prefix=True)
    ok_prefixed = _post_raw_webhook(client, pretty_bytes_a, signature=valid_prefixed_sig)
    assert ok_prefixed.status_code == 200, ok_prefixed.text
    assert ok_prefixed.json()["status"] == "processed"
    assert ok_prefixed.json()["processed"] is True

    # Raw hex digest (without 'sha256=' prefix) MUST also be accepted
    raw_bytes_b = json.dumps(
        {
            "event_id": "evt_raw_hex_no_prefix",
            "event_type": "payment.approved",
            "gateway_payment_id": payment_b["external_id"],
            "status": "approved",
        }
    ).encode("utf-8")
    valid_raw_hex = _sign_body(raw_bytes_b, test_settings.webhook_secret, include_prefix=False)
    ok_raw_hex = _post_raw_webhook(client, raw_bytes_b, signature=valid_raw_hex)
    assert ok_raw_hex.status_code == 200, ok_raw_hex.text
    assert ok_raw_hex.json()["status"] == "processed"
    assert ok_raw_hex.json()["processed"] is True


def test_webhook_rejects_payload_exceeding_32kb_with_413(
    client: Any,
    db_session: Session,
    test_settings: Any,
) -> None:
    from app.db.models import Payment, PaymentStatus, WebhookEvent

    _token, payment = _create_payment(client, email="wh-oversized@example.com")
    oversized_payload = {
        "event_id": "evt_oversized_001",
        "event_type": "payment.approved",
        "gateway_payment_id": payment["external_id"],
        "status": "approved",
        "reason": "x" * (33 * 1024),
    }
    raw_body = json.dumps(oversized_payload).encode("utf-8")
    assert len(raw_body) > 32 * 1024

    signature = _sign_body(raw_body, test_settings.webhook_secret)
    response = _post_raw_webhook(client, raw_body, signature=signature)
    assert response.status_code == 413, response.text

    db_session.expire_all()
    db_payment = db_session.get(Payment, uuid.UUID(str(payment["id"])))
    assert db_payment is not None
    assert db_payment.status == PaymentStatus.PENDING
    assert db_session.scalar(select(func.count()).select_from(WebhookEvent)) == 0


# ---------------------------------------------------------------------------
# Valid Webhook Transitions & Audit Persistence
# ---------------------------------------------------------------------------


def test_webhook_valid_transition_updates_payment_creates_payment_event_and_webhook_log(
    client: Any,
    db_session: Session,
    test_settings: Any,
) -> None:
    from app.db.models import Payment, PaymentEvent, PaymentStatus, WebhookEvent

    _token, payment = _create_payment(client, email="wh-valid@example.com")
    payment_uuid = uuid.UUID(str(payment["id"]))

    raw_body = json.dumps(
        {
            "event_id": "evt_approve_001",
            "event_type": "payment.approved",
            "gateway_payment_id": payment["external_id"],
            "status": "approved",
            "reason": "Settled by acquirer",
        }
    ).encode("utf-8")
    signature = _sign_body(raw_body, test_settings.webhook_secret)

    # No JWT Authorization header is sent — webhook authenticates strictly via HMAC
    response = _post_raw_webhook(client, raw_body, signature=signature)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "processed"
    assert body["processed"] is True
    assert body["event_id"] == "evt_approve_001"

    db_session.expire_all()
    db_payment = db_session.get(Payment, payment_uuid)
    assert db_payment is not None
    assert db_payment.status == PaymentStatus.APPROVED

    payment_events = list(
        db_session.scalars(
            select(PaymentEvent).where(PaymentEvent.payment_id == payment_uuid).order_by(PaymentEvent.created_at.asc())
        )
    )
    assert len(payment_events) == 2
    wh_payment_event = payment_events[-1]
    assert wh_payment_event.event_type == "payment.approved"
    assert wh_payment_event.previous_status == PaymentStatus.PENDING
    assert wh_payment_event.new_status == PaymentStatus.APPROVED
    assert wh_payment_event.payload.get("source") == "webhook"
    assert wh_payment_event.payload.get("reason") == "Settled by acquirer"

    webhook_event = db_session.scalar(select(WebhookEvent).where(WebhookEvent.external_event_id == "evt_approve_001"))
    assert webhook_event is not None
    assert webhook_event.event_type == "payment.approved"
    assert webhook_event.payment_id == payment_uuid
    assert webhook_event.signature_valid is True
    assert webhook_event.processed is True
    assert webhook_event.processed_at is not None
    assert isinstance(webhook_event.payload, dict)


@pytest.mark.parametrize(
    ("setup_approve", "target_status", "event_type"),
    [
        (False, "declined", "payment.declined"),
        (False, "failed", "payment.failed"),
        (False, "cancelled", "payment.cancelled"),
        (True, "refunded", "payment.refunded"),
    ],
)
def test_webhook_supports_all_valid_lifecycle_transitions(
    client: Any,
    db_session: Session,
    test_settings: Any,
    setup_approve: bool,
    target_status: str,
    event_type: str,
) -> None:
    from app.db.models import Payment

    token, payment = _create_payment(client, email=f"wh-tr-{target_status}@example.com")
    if setup_approve:
        approve_resp = client.post(
            f"/api/v1/payments/{payment['id']}/approve",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert approve_resp.status_code == 200

    event_id = f"evt_tr_{target_status}_{uuid.uuid4().hex[:6]}"
    raw_body = json.dumps(
        {
            "event_id": event_id,
            "event_type": event_type,
            "gateway_payment_id": payment["external_id"],
            "status": target_status,
        }
    ).encode("utf-8")

    resp = _post_raw_webhook(client, raw_body, signature=_sign_body(raw_body, test_settings.webhook_secret))
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "processed"
    assert resp.json()["processed"] is True

    db_session.expire_all()
    db_payment = db_session.get(Payment, uuid.UUID(str(payment["id"])))
    assert db_payment is not None
    assert db_payment.status == target_status


# ---------------------------------------------------------------------------
# Idempotency by event_id
# ---------------------------------------------------------------------------


def test_webhook_duplicate_event_id_returns_200_duplicate_without_duplicating_events(
    client: Any,
    db_session: Session,
    test_settings: Any,
) -> None:
    from app.db.models import Payment, PaymentEvent, PaymentStatus, WebhookEvent

    _token, payment = _create_payment(client, email="wh-duplicate@example.com")
    payment_uuid = uuid.UUID(str(payment["id"]))

    raw_body = json.dumps(
        {
            "event_id": "evt_idempotent_001",
            "event_type": "payment.approved",
            "gateway_payment_id": payment["external_id"],
            "status": "approved",
            "reason": "First delivery",
        }
    ).encode("utf-8")
    signature = _sign_body(raw_body, test_settings.webhook_secret)

    first = _post_raw_webhook(client, raw_body, signature=signature)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "processed"
    assert first.json()["processed"] is True

    second = _post_raw_webhook(client, raw_body, signature=signature)
    assert second.status_code == 200, second.text
    second_body = second.json()
    assert second_body["status"] == "duplicate"
    assert second_body["processed"] is False
    assert second_body["event_id"] == "evt_idempotent_001"

    db_session.expire_all()
    db_payment = db_session.get(Payment, payment_uuid)
    assert db_payment is not None
    assert db_payment.status == PaymentStatus.APPROVED

    payment_event_count = db_session.scalar(
        select(func.count()).select_from(PaymentEvent).where(PaymentEvent.payment_id == payment_uuid)
    )
    webhook_event_count = db_session.scalar(
        select(func.count()).select_from(WebhookEvent).where(WebhookEvent.external_event_id == "evt_idempotent_001")
    )
    assert payment_event_count == 2  # payment.created + single payment.approved
    assert webhook_event_count == 1


# ---------------------------------------------------------------------------
# Out-of-Order / Invalid Transitions via Webhook
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("setup_actions", "expected_preserved_status", "incoming_status"),
    [
        (["approve", "refund"], "refunded", "approved"),
        (["decline"], "declined", "approved"),
        (["cancel"], "cancelled", "approved"),
        (["approve"], "approved", "approved"),
    ],
)
def test_webhook_invalid_transition_keeps_state_intact_logs_event_and_returns_ignored(
    client: Any,
    db_session: Session,
    test_settings: Any,
    setup_actions: list[str],
    expected_preserved_status: str,
    incoming_status: str,
) -> None:
    from app.db.models import Payment, PaymentEvent, WebhookEvent

    token, payment = _create_payment(client, email=f"wh-ooo-{uuid.uuid4().hex[:8]}@example.com")
    payment_uuid = uuid.UUID(str(payment["id"]))

    for step in setup_actions:
        step_resp = client.post(
            f"/api/v1/payments/{payment['id']}/{step}",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert step_resp.status_code == 200

    events_before = db_session.scalar(
        select(func.count()).select_from(PaymentEvent).where(PaymentEvent.payment_id == payment_uuid)
    )

    event_id = f"evt_ooo_{uuid.uuid4().hex[:8]}"
    raw_body = json.dumps(
        {
            "event_id": event_id,
            "event_type": f"payment.{incoming_status}",
            "gateway_payment_id": payment["external_id"],
            "status": incoming_status,
            "reason": "Delayed out-of-order delivery",
        }
    ).encode("utf-8")

    resp = _post_raw_webhook(client, raw_body, signature=_sign_body(raw_body, test_settings.webhook_secret))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "ignored"
    assert body["processed"] is False
    assert body["event_id"] == event_id

    db_session.expire_all()
    db_payment = db_session.get(Payment, payment_uuid)
    assert db_payment is not None
    assert db_payment.status == expected_preserved_status

    events_after = db_session.scalar(
        select(func.count()).select_from(PaymentEvent).where(PaymentEvent.payment_id == payment_uuid)
    )
    assert events_after == events_before

    webhook_row = db_session.scalar(select(WebhookEvent).where(WebhookEvent.external_event_id == event_id))
    assert webhook_row is not None
    assert webhook_row.payment_id == payment_uuid
    assert webhook_row.signature_valid is True
    assert webhook_row.processed is False


# ---------------------------------------------------------------------------
# Unknown Payment Handling
# ---------------------------------------------------------------------------


def test_webhook_unknown_payment_records_webhook_event_and_returns_ignored(
    client: Any,
    db_session: Session,
    test_settings: Any,
) -> None:
    from app.db.models import WebhookEvent

    event_id = "evt_unknown_payment_001"
    raw_body = json.dumps(
        {
            "event_id": event_id,
            "event_type": "payment.approved",
            "gateway_payment_id": "payments_doesnotexist123456",
            "status": "approved",
        }
    ).encode("utf-8")

    resp = _post_raw_webhook(client, raw_body, signature=_sign_body(raw_body, test_settings.webhook_secret))
    assert resp.status_code in (200, 202), resp.text
    body = resp.json()
    assert body["status"] == "ignored"
    assert body["processed"] is False
    assert body["event_id"] == event_id
    assert "Traceback" not in resp.text
    assert test_settings.webhook_secret not in resp.text

    db_session.expire_all()
    webhook_row = db_session.scalar(select(WebhookEvent).where(WebhookEvent.external_event_id == event_id))
    assert webhook_row is not None
    assert webhook_row.payment_id is None
    assert webhook_row.signature_valid is True
    assert webhook_row.processed is False


# ---------------------------------------------------------------------------
# OpenAPI Webhook Contract
# ---------------------------------------------------------------------------


def test_openapi_documents_webhook_endpoint_with_hmac_header_and_no_jwt_security(client: Any) -> None:
    response = client.get("/openapi.json")
    assert response.status_code == 200
    schema = response.json()

    webhook_path = schema.get("paths", {}).get("/api/v1/webhooks/payments")
    assert webhook_path is not None, "Expected /api/v1/webhooks/payments in OpenAPI schema"
    post_op = webhook_path.get("post")
    assert post_op is not None
    assert "Webhooks" in post_op.get("tags", [])
    assert not post_op.get("security"), "Webhook endpoint must NOT require JWT Bearer security"

    responses = set(post_op.get("responses", {}).keys())
    assert {"200", "401", "413"}.issubset(responses)

    header_params = [
        p.get("name", "").lower()
        for p in post_op.get("parameters", [])
        if isinstance(p, dict) and p.get("in") == "header"
    ]
    assert "x-webhook-signature" in header_params
