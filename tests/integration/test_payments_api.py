from __future__ import annotations

import json
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.gateway.base import GatewayCreatePaymentRequest, GatewayPaymentResponse
from app.gateway.exceptions import (
    GatewayAuthenticationError,
    GatewayConnectionError,
    GatewayError,
    GatewayPayloadTooLargeError,
    GatewayRateLimitError,
    GatewayServerError,
    GatewayTimeoutError,
    GatewayUnavailableError,
    GatewayValidationError,
)
from app.gateway.mock_client import MockJuntosSeFazGatewayClient

# ---------------------------------------------------------------------------
# Helpers & Test Doubles
# ---------------------------------------------------------------------------


def _ephemeral_password() -> str:
    return f"Tmp-{secrets.token_urlsafe(12)}!9"


def _register_and_login(
    client: Any,
    *,
    email: str,
    password: str | None = None,
    full_name: str = "Test User",
) -> tuple[str, dict[str, Any]]:
    resolved_password = password if password is not None else _ephemeral_password()
    reg_resp = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": resolved_password, "full_name": full_name},
    )
    assert reg_resp.status_code == 201, reg_resp.text

    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": resolved_password},
    )
    assert login_resp.status_code == 200, login_resp.text
    body = login_resp.json()
    return str(body["access_token"]), dict(body["user"])


def _auth_headers(token: str, *, idempotency_key: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {token}"}
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    return headers


def _event_field(event: dict[str, Any], field: str) -> Any:
    """Read an audit attribute from either top-level event fields or event['payload']."""
    if field in event and event[field] is not None:
        return event[field]
    payload = event.get("payload")
    if isinstance(payload, dict):
        return payload.get(field)
    return None


class _SpyGatewayClient:
    """Wrapper around MockJuntosSeFazGatewayClient recording every gateway call."""

    def __init__(self, inner: MockJuntosSeFazGatewayClient | None = None) -> None:
        self._inner = inner or MockJuntosSeFazGatewayClient()
        self.create_calls: list[GatewayCreatePaymentRequest] = []
        self.get_calls: list[str] = []
        self.action_calls: list[tuple[str, str, str | None]] = []

    def create_payment(self, request: GatewayCreatePaymentRequest) -> GatewayPaymentResponse:
        self.create_calls.append(request)
        return self._inner.create_payment(request)

    def get_payment(self, payment_id: str) -> GatewayPaymentResponse:
        self.get_calls.append(payment_id)
        return self._inner.get_payment(payment_id)

    def approve_payment(self, payment_id: str, reason: str | None = None) -> GatewayPaymentResponse:
        self.action_calls.append(("approve", payment_id, reason))
        return self._inner.approve_payment(payment_id, reason=reason)

    def decline_payment(self, payment_id: str, reason: str | None = None) -> GatewayPaymentResponse:
        self.action_calls.append(("decline", payment_id, reason))
        return self._inner.decline_payment(payment_id, reason=reason)

    def cancel_payment(self, payment_id: str, reason: str | None = None) -> GatewayPaymentResponse:
        self.action_calls.append(("cancel", payment_id, reason))
        return self._inner.cancel_payment(payment_id, reason=reason)

    def refund_payment(self, payment_id: str, reason: str | None = None) -> GatewayPaymentResponse:
        self.action_calls.append(("refund", payment_id, reason))
        return self._inner.refund_payment(payment_id, reason=reason)

    def close(self) -> None:
        self._inner.close()


class _FailingGatewayClient:
    """Gateway double that raises a configured GatewayError on create or lifecycle actions."""

    def __init__(
        self,
        error: GatewayError,
        *,
        fail_on: str = "create",
        inner: MockJuntosSeFazGatewayClient | None = None,
    ) -> None:
        self._error = error
        self._fail_on = fail_on
        self._inner = inner or MockJuntosSeFazGatewayClient()

    def create_payment(self, request: GatewayCreatePaymentRequest) -> GatewayPaymentResponse:
        if self._fail_on == "create":
            raise self._error
        return self._inner.create_payment(request)

    def get_payment(self, payment_id: str) -> GatewayPaymentResponse:
        if self._fail_on == "get":
            raise self._error
        return self._inner.get_payment(payment_id)

    def approve_payment(self, payment_id: str, reason: str | None = None) -> GatewayPaymentResponse:
        if self._fail_on == "action":
            raise self._error
        return self._inner.approve_payment(payment_id, reason=reason)

    def decline_payment(self, payment_id: str, reason: str | None = None) -> GatewayPaymentResponse:
        if self._fail_on == "action":
            raise self._error
        return self._inner.decline_payment(payment_id, reason=reason)

    def cancel_payment(self, payment_id: str, reason: str | None = None) -> GatewayPaymentResponse:
        if self._fail_on == "action":
            raise self._error
        return self._inner.cancel_payment(payment_id, reason=reason)

    def refund_payment(self, payment_id: str, reason: str | None = None) -> GatewayPaymentResponse:
        if self._fail_on == "action":
            raise self._error
        return self._inner.refund_payment(payment_id, reason=reason)

    def close(self) -> None:
        self._inner.close()


class _SyncStatusGatewayClient(_SpyGatewayClient):
    """Spy gateway allowing tests to force the status returned by get_payment()."""

    def __init__(self, forced_get_status: str) -> None:
        super().__init__()
        self._forced_get_status = forced_get_status

    def get_payment(self, payment_id: str) -> GatewayPaymentResponse:
        response = super().get_payment(payment_id)
        return response.model_copy(update={"status": self._forced_get_status})


# ---------------------------------------------------------------------------
# Authentication Guard (401 Unauthorized)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("http_method", "path", "payload"),
    [
        ("POST", "/api/v1/payments", {"amount": 100.0, "method": "pix"}),
        ("GET", "/api/v1/payments", None),
        ("GET", f"/api/v1/payments/{uuid.uuid4()}", None),
        ("GET", f"/api/v1/payments/{uuid.uuid4()}/events", None),
        ("POST", f"/api/v1/payments/{uuid.uuid4()}/approve", {}),
        ("POST", f"/api/v1/payments/{uuid.uuid4()}/decline", {}),
        ("POST", f"/api/v1/payments/{uuid.uuid4()}/cancel", {}),
        ("POST", f"/api/v1/payments/{uuid.uuid4()}/refund", {}),
    ],
)
def test_payments_endpoints_require_valid_bearer_token(
    client: Any,
    http_method: str,
    path: str,
    payload: dict[str, Any] | None,
) -> None:
    no_auth = client.request(http_method, path, json=payload)
    assert no_auth.status_code == 401

    bad_auth = client.request(
        http_method,
        path,
        json=payload,
        headers={"Authorization": "Bearer invalid.jwt.token"},
    )
    assert bad_auth.status_code == 401


# ---------------------------------------------------------------------------
# POST /api/v1/payments — Creation, Methods, Validation & Persistence
# ---------------------------------------------------------------------------


def test_create_pix_payment_persists_record_and_initial_event(
    client: Any,
    db_session: Session,
) -> None:
    from app.db.models import Payment, PaymentEvent, PaymentStatus

    token, user = _register_and_login(client, email="pix-owner@example.com", full_name="Pix Owner")

    payload = {
        "amount": 199.90,
        "currency": "BRL",
        "method": "pix",
        "reference": "order-pix-001",
        "description": "PIX order checkout",
        "customer_name": "Maria Souza",
        "customer_email": "maria@example.com",
        "customer_document": "12345678901",
        "metadata": {"order_id": "order-pix-001", "channel": "web"},
    }
    response = client.post(
        "/api/v1/payments",
        json=payload,
        headers=_auth_headers(token, idempotency_key="idem-pix-001"),
    )

    assert response.status_code == 201, response.text
    data = response.json()

    payment_uuid = uuid.UUID(str(data["id"]))
    assert data["external_id"].startswith("payments_")
    assert data["status"] == PaymentStatus.PENDING
    assert Decimal(str(data["amount"])) == Decimal("199.90")
    assert data["currency"] == "BRL"
    assert data["method"] == "pix"
    assert data["description"] == "PIX order checkout"
    assert data["customer_name"] == "Maria Souza"
    assert data["customer_email"] == "maria@example.com"
    assert data["customer_document"] == "12345678901"
    assert data["metadata"] == {"order_id": "order-pix-001", "channel": "web"}
    assert isinstance(data["pix_code"], str)
    assert data["pix_code"].startswith("SIMULATED_PIX_NOT_PAYABLE_")
    assert data["gateway_mode"] == "mock"
    assert data["created_at"]
    assert data["updated_at"]

    db_session.expire_all()
    db_payment = db_session.get(Payment, payment_uuid)
    assert db_payment is not None
    assert str(db_payment.user_id) == str(user["id"])
    assert db_payment.idempotency_key == "idem-pix-001"
    assert db_payment.external_id == data["external_id"]
    assert db_payment.amount == Decimal("199.90")
    assert db_payment.currency == "BRL"
    assert db_payment.payment_method == "pix"
    assert db_payment.status == PaymentStatus.PENDING
    assert db_payment.description == "PIX order checkout"
    assert db_payment.customer_name == "Maria Souza"
    assert db_payment.customer_email == "maria@example.com"
    assert db_payment.customer_document == "12345678901"
    assert db_payment.gateway_mode == "mock"
    assert isinstance(db_payment.gateway_response, dict)

    events = list(
        db_session.scalars(
            select(PaymentEvent).where(PaymentEvent.payment_id == payment_uuid).order_by(PaymentEvent.created_at.asc())
        )
    )
    assert len(events) == 1
    assert events[0].event_type == "payment.created"
    assert events[0].previous_status is None
    assert events[0].new_status == PaymentStatus.PENDING
    assert isinstance(events[0].payload, dict)


@pytest.mark.parametrize("method", ["card", "boleto"])
def test_create_non_pix_payment_has_no_pix_code_and_defaults_currency_to_brl(
    client: Any,
    db_session: Session,
    method: str,
) -> None:
    from app.db.models import Payment, PaymentStatus

    token, _user = _register_and_login(client, email=f"{method}-owner@example.com")

    response = client.post(
        "/api/v1/payments",
        json={"amount": 75.25, "method": method, "description": f"Payment via {method}"},
        headers=_auth_headers(token),
    )

    assert response.status_code == 201, response.text
    data = response.json()
    assert data["method"] == method
    assert data["currency"] == "BRL"
    assert data["status"] == PaymentStatus.PENDING
    assert data["pix_code"] is None
    assert Decimal(str(data["amount"])) == Decimal("75.25")

    db_payment = db_session.get(Payment, uuid.UUID(str(data["id"])))
    assert db_payment is not None
    assert db_payment.payment_method == method
    assert db_payment.currency == "BRL"
    assert db_payment.idempotency_key


@pytest.mark.parametrize(
    "invalid_payload",
    [
        {"amount": 0, "method": "pix"},
        {"amount": -15.00, "method": "pix"},
        {"amount": 50.00, "method": "crypto"},
        {"amount": 50.00, "method": "pix", "currency": "INVALID"},
    ],
)
def test_create_payment_rejects_invalid_payload_with_422(
    client: Any,
    db_session: Session,
    invalid_payload: dict[str, Any],
) -> None:
    from app.db.models import Payment

    token, _user = _register_and_login(client, email=f"invalid-{uuid.uuid4().hex[:8]}@example.com")

    response = client.post(
        "/api/v1/payments",
        json=invalid_payload,
        headers=_auth_headers(token),
    )
    assert response.status_code == 422

    count = db_session.scalar(select(func.count()).select_from(Payment))
    assert count == 0


# ---------------------------------------------------------------------------
# Idempotency via Idempotency-Key Header
# ---------------------------------------------------------------------------


def test_idempotency_key_replays_existing_payment_without_duplicate_or_second_gateway_call(
    app: Any,
    client: Any,
    db_session: Session,
) -> None:
    from app.api.v1.deps import get_gateway_client
    from app.db.models import Payment, PaymentEvent

    spy = _SpyGatewayClient()
    app.dependency_overrides[get_gateway_client] = lambda: spy

    token, _user = _register_and_login(client, email="idem-replay@example.com")
    headers = _auth_headers(token, idempotency_key="idem-replay-key-001")
    payload = {
        "amount": 120.00,
        "currency": "BRL",
        "method": "pix",
        "reference": "order-idem-1",
        "metadata": {"attempt": 1},
    }

    first = client.post("/api/v1/payments", json=payload, headers=headers)
    assert first.status_code == 201, first.text
    assert first.headers.get("x-idempotency-replayed", "").lower() != "true"

    second = client.post("/api/v1/payments", json=payload, headers=headers)
    assert second.status_code == 200, second.text
    assert second.headers.get("x-idempotency-replayed", "").lower() == "true"

    assert second.json()["id"] == first.json()["id"]
    assert second.json()["external_id"] == first.json()["external_id"]
    assert len(spy.create_calls) == 1

    payment_count = db_session.scalar(select(func.count()).select_from(Payment))
    event_count = db_session.scalar(select(func.count()).select_from(PaymentEvent))
    assert payment_count == 1
    assert event_count == 1


def test_idempotency_key_conflict_on_different_payload_returns_409(
    app: Any,
    client: Any,
    db_session: Session,
) -> None:
    from app.api.v1.deps import get_gateway_client
    from app.db.models import Payment

    spy = _SpyGatewayClient()
    app.dependency_overrides[get_gateway_client] = lambda: spy

    token, _user = _register_and_login(client, email="idem-conflict@example.com")
    headers = _auth_headers(token, idempotency_key="idem-conflict-key-001")

    first = client.post(
        "/api/v1/payments",
        json={"amount": 100.00, "currency": "BRL", "method": "pix"},
        headers=headers,
    )
    assert first.status_code == 201, first.text

    conflict = client.post(
        "/api/v1/payments",
        json={"amount": 250.00, "currency": "BRL", "method": "pix"},
        headers=headers,
    )
    assert conflict.status_code == 409, conflict.text
    assert len(spy.create_calls) == 1

    payment_count = db_session.scalar(select(func.count()).select_from(Payment))
    assert payment_count == 1


def test_idempotency_key_is_isolated_between_different_users(
    client: Any,
    db_session: Session,
) -> None:
    from app.db.models import Payment

    token_a, _user_a = _register_and_login(client, email="idem-user-a@example.com")
    token_b, _user_b = _register_and_login(client, email="idem-user-b@example.com")
    shared_key = "shared-idem-key-xyz"
    payload = {"amount": 88.50, "currency": "BRL", "method": "card"}

    resp_a = client.post("/api/v1/payments", json=payload, headers=_auth_headers(token_a, idempotency_key=shared_key))
    resp_b = client.post("/api/v1/payments", json=payload, headers=_auth_headers(token_b, idempotency_key=shared_key))

    assert resp_a.status_code == 201, resp_a.text
    assert resp_b.status_code == 201, resp_b.text
    assert resp_a.json()["id"] != resp_b.json()["id"]
    assert resp_a.json()["external_id"] != resp_b.json()["external_id"]

    payment_count = db_session.scalar(select(func.count()).select_from(Payment))
    assert payment_count == 2


# ---------------------------------------------------------------------------
# Gateway Error Mapping & Secret/Stacktrace Redaction
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("gateway_exc", "expected_status"),
    [
        (GatewayValidationError("Invalid field value", status_code=422, gateway_error_code="validation_error"), 422),
        (
            GatewayPayloadTooLargeError("Payload exceeds 32 KB limit", status_code=413, gateway_error_code="too_large"),
            413,
        ),
        (GatewayRateLimitError("Rate limit exceeded", status_code=429, gateway_error_code="rate_limit"), 429),
        (
            GatewayAuthenticationError(
                "Unauthorized Bearer leaked_gateway_secret_token_999",
                status_code=401,
                gateway_error_code="unauthorized",
            ),
            502,
        ),
        (
            GatewayServerError(
                "Upstream 500 internal error with token=leaked_gateway_secret_token_999",
                status_code=500,
                gateway_error_code="internal_error",
            ),
            502,
        ),
        (
            GatewayConnectionError(
                "Connection refused while sending Bearer leaked_gateway_secret_token_999",
                gateway_error_code="connection_error",
            ),
            502,
        ),
        (GatewayUnavailableError("Service unavailable", status_code=503, gateway_error_code="unavailable"), 503),
        (GatewayTimeoutError("Gateway timed out", gateway_error_code="timeout"), 504),
    ],
)
def test_create_payment_maps_gateway_errors_without_leaking_secrets_or_stacktraces(
    app: Any,
    client: Any,
    db_session: Session,
    test_settings: Any,
    gateway_exc: GatewayError,
    expected_status: int,
) -> None:
    from app.api.v1.deps import get_gateway_client
    from app.db.models import Payment, PaymentEvent

    app.dependency_overrides[get_gateway_client] = lambda: _FailingGatewayClient(gateway_exc, fail_on="create")

    token, _user = _register_and_login(client, email=f"gw-err-{uuid.uuid4().hex[:8]}@example.com")
    response = client.post(
        "/api/v1/payments",
        json={"amount": 100.00, "method": "pix"},
        headers=_auth_headers(token),
    )

    assert response.status_code == expected_status, response.text
    body = response.json()
    assert "detail" in body

    raw_text = response.text
    assert "Traceback" not in raw_text
    assert 'File "' not in raw_text
    assert "leaked_gateway_secret_token_999" not in raw_text
    assert test_settings.jwt_secret_key not in raw_text
    assert test_settings.webhook_secret not in raw_text

    assert db_session.scalar(select(func.count()).select_from(Payment)) == 0
    assert db_session.scalar(select(func.count()).select_from(PaymentEvent)) == 0


# ---------------------------------------------------------------------------
# User Ownership Isolation (404 Not Found)
# ---------------------------------------------------------------------------


def test_user_cannot_view_list_events_or_mutate_another_users_payment(
    client: Any,
    db_session: Session,
) -> None:
    from app.db.models import Payment, PaymentStatus

    token_a, _user_a = _register_and_login(client, email="owner-a@example.com")
    token_b, _user_b = _register_and_login(client, email="intruder-b@example.com")

    created = client.post(
        "/api/v1/payments",
        json={"amount": 250.00, "method": "pix", "reference": "secret-order-a"},
        headers=_auth_headers(token_a),
    )
    assert created.status_code == 201, created.text
    payment_id = created.json()["id"]

    # User B listing sees zero payments
    list_b = client.get("/api/v1/payments", headers=_auth_headers(token_b))
    assert list_b.status_code == 200
    assert list_b.json()["items"] == []
    assert list_b.json()["total"] == 0

    # User B receives 404 on direct lookup, events, and all lifecycle mutations
    assert client.get(f"/api/v1/payments/{payment_id}", headers=_auth_headers(token_b)).status_code == 404
    assert client.get(f"/api/v1/payments/{payment_id}/events", headers=_auth_headers(token_b)).status_code == 404
    for action in ("approve", "decline", "cancel", "refund"):
        action_resp = client.post(
            f"/api/v1/payments/{payment_id}/{action}",
            json={"reason": "Unauthorized attempt"},
            headers=_auth_headers(token_b),
        )
        assert action_resp.status_code == 404, f"Expected 404 for cross-user {action}, got {action_resp.status_code}"

    # Payment of User A remains untouched
    db_session.expire_all()
    db_payment = db_session.get(Payment, uuid.UUID(str(payment_id)))
    assert db_payment is not None
    assert db_payment.status == PaymentStatus.PENDING


def test_nonexistent_payment_id_returns_404_across_detail_events_and_actions(client: Any) -> None:
    token, _user = _register_and_login(client, email="missing-id@example.com")
    missing_id = uuid.uuid4()

    # Confirm the payments router is mounted before asserting resource-level 404 responses
    list_resp = client.get("/api/v1/payments", headers=_auth_headers(token))
    assert list_resp.status_code == 200

    assert client.get(f"/api/v1/payments/{missing_id}", headers=_auth_headers(token)).status_code == 404
    assert client.get(f"/api/v1/payments/{missing_id}/events", headers=_auth_headers(token)).status_code == 404
    for action in ("approve", "decline", "cancel", "refund"):
        assert client.post(f"/api/v1/payments/{missing_id}/{action}", headers=_auth_headers(token)).status_code == 404


# ---------------------------------------------------------------------------
# GET /api/v1/payments — Pagination & Filtering
# ---------------------------------------------------------------------------


def test_list_payments_supports_pagination_metadata_and_user_isolation(client: Any) -> None:
    token_a, _user_a = _register_and_login(client, email="pager-a@example.com")
    token_b, _user_b = _register_and_login(client, email="pager-b@example.com")

    created_ids_a: set[str] = set()
    for idx in range(5):
        resp = client.post(
            "/api/v1/payments",
            json={"amount": 10.0 + idx, "method": "pix", "reference": f"ref-a-{idx}"},
            headers=_auth_headers(token_a),
        )
        assert resp.status_code == 201
        created_ids_a.add(resp.json()["id"])

    for idx in range(2):
        resp_b = client.post(
            "/api/v1/payments",
            json={"amount": 99.0 + idx, "method": "card", "reference": f"ref-b-{idx}"},
            headers=_auth_headers(token_b),
        )
        assert resp_b.status_code == 201

    page_1 = client.get("/api/v1/payments?page=1&page_size=2", headers=_auth_headers(token_a))
    assert page_1.status_code == 200
    body_1 = page_1.json()
    assert body_1["total"] == 5
    assert body_1["page"] == 1
    assert body_1["page_size"] == 2
    assert body_1["total_pages"] == 3
    assert len(body_1["items"]) == 2

    page_2 = client.get("/api/v1/payments?page=2&page_size=2", headers=_auth_headers(token_a))
    assert page_2.status_code == 200
    assert len(page_2.json()["items"]) == 2

    page_3 = client.get("/api/v1/payments?page=3&page_size=2", headers=_auth_headers(token_a))
    assert page_3.status_code == 200
    body_3 = page_3.json()
    assert len(body_3["items"]) == 1
    assert body_3["total"] == 5
    assert body_3["total_pages"] == 3

    returned_ids = {item["id"] for page_resp in (page_1, page_2, page_3) for item in page_resp.json()["items"]}
    assert returned_ids == created_ids_a

    # Invalid pagination bounds
    assert client.get("/api/v1/payments?page=0&page_size=10", headers=_auth_headers(token_a)).status_code == 422
    assert client.get("/api/v1/payments?page=1&page_size=0", headers=_auth_headers(token_a)).status_code == 422


def test_list_payments_filters_by_status_method_reference_and_date_range(
    client: Any,
    db_session: Session,
) -> None:
    from app.db.models import Payment

    token, _user = _register_and_login(client, email="filters@example.com")

    p1 = client.post(
        "/api/v1/payments",
        json={"amount": 50.0, "method": "pix", "reference": "order-alpha"},
        headers=_auth_headers(token),
    ).json()
    p2 = client.post(
        "/api/v1/payments",
        json={"amount": 60.0, "method": "card", "reference": "order-beta"},
        headers=_auth_headers(token),
    ).json()
    p3 = client.post(
        "/api/v1/payments",
        json={"amount": 70.0, "method": "boleto", "reference": "order-gamma"},
        headers=_auth_headers(token),
    ).json()

    assert client.post(f"/api/v1/payments/{p1['id']}/approve", headers=_auth_headers(token)).status_code == 200
    assert client.post(f"/api/v1/payments/{p3['id']}/cancel", headers=_auth_headers(token)).status_code == 200

    # Set deterministic created_at timestamps for created_from / created_to tests
    base_time = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    timestamps = {
        p1["id"]: base_time,
        p2["id"]: base_time + timedelta(days=1),
        p3["id"]: base_time + timedelta(days=2),
    }
    for payment_id, ts in timestamps.items():
        row = db_session.get(Payment, uuid.UUID(str(payment_id)))
        assert row is not None
        row.created_at = ts
    db_session.commit()

    by_status = client.get("/api/v1/payments?status=approved", headers=_auth_headers(token))
    assert by_status.status_code == 200
    assert [item["id"] for item in by_status.json()["items"]] == [p1["id"]]

    by_method = client.get("/api/v1/payments?method=card", headers=_auth_headers(token))
    assert by_method.status_code == 200
    assert [item["id"] for item in by_method.json()["items"]] == [p2["id"]]

    by_reference = client.get("/api/v1/payments?reference=order-gamma", headers=_auth_headers(token))
    assert by_reference.status_code == 200
    assert [item["id"] for item in by_reference.json()["items"]] == [p3["id"]]

    by_dates = client.get(
        "/api/v1/payments",
        params={
            "created_from": "2026-12-02T00:00:00Z",
            "created_to": "2026-12-02T23:59:59Z",
        },
        headers=_auth_headers(token),
    )
    assert by_dates.status_code == 200
    assert [item["id"] for item in by_dates.json()["items"]] == [p2["id"]]


# ---------------------------------------------------------------------------
# GET /api/v1/payments/{payment_id} — Detail & Optional Gateway Sync
# ---------------------------------------------------------------------------


def test_get_payment_returns_record_without_gateway_call_when_sync_is_false(
    app: Any,
    client: Any,
) -> None:
    from app.api.v1.deps import get_gateway_client

    spy = _SpyGatewayClient()
    app.dependency_overrides[get_gateway_client] = lambda: spy

    token, _user = _register_and_login(client, email="detail-nosync@example.com")
    created = client.post(
        "/api/v1/payments",
        json={"amount": 42.00, "method": "pix"},
        headers=_auth_headers(token),
    ).json()

    resp = client.get(f"/api/v1/payments/{created['id']}", headers=_auth_headers(token))
    assert resp.status_code == 200
    assert resp.json()["id"] == created["id"]
    assert spy.get_calls == []


def test_get_payment_sync_applies_valid_forward_gateway_status_transition(
    app: Any,
    client: Any,
    db_session: Session,
) -> None:
    from app.api.v1.deps import get_gateway_client
    from app.db.models import Payment, PaymentEvent, PaymentStatus

    sync_gw = _SyncStatusGatewayClient(forced_get_status="approved")
    app.dependency_overrides[get_gateway_client] = lambda: sync_gw

    token, _user = _register_and_login(client, email="sync-forward@example.com")
    created = client.post(
        "/api/v1/payments",
        json={"amount": 130.00, "method": "pix"},
        headers=_auth_headers(token),
    ).json()
    payment_uuid = uuid.UUID(str(created["id"]))

    resp = client.get(f"/api/v1/payments/{created['id']}?sync=true", headers=_auth_headers(token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == PaymentStatus.APPROVED
    assert sync_gw.get_calls == [created["external_id"]]

    db_session.expire_all()
    db_payment = db_session.get(Payment, payment_uuid)
    assert db_payment is not None
    assert db_payment.status == PaymentStatus.APPROVED

    events = list(
        db_session.scalars(
            select(PaymentEvent).where(PaymentEvent.payment_id == payment_uuid).order_by(PaymentEvent.created_at.asc())
        )
    )
    assert len(events) == 2
    assert events[-1].previous_status == PaymentStatus.PENDING
    assert events[-1].new_status == PaymentStatus.APPROVED


def test_get_payment_sync_preserves_local_state_when_gateway_returns_regressive_status(
    app: Any,
    client: Any,
    db_session: Session,
) -> None:
    from app.api.v1.deps import get_gateway_client
    from app.db.models import Payment, PaymentEvent, PaymentStatus

    # Simulate stateless staging gateway returning 'pending' even after local approval
    sync_gw = _SyncStatusGatewayClient(forced_get_status="pending")
    app.dependency_overrides[get_gateway_client] = lambda: sync_gw

    token, _user = _register_and_login(client, email="sync-no-regress@example.com")
    created = client.post(
        "/api/v1/payments",
        json={"amount": 140.00, "method": "card"},
        headers=_auth_headers(token),
    ).json()
    payment_uuid = uuid.UUID(str(created["id"]))

    approved = client.post(
        f"/api/v1/payments/{created['id']}/approve",
        json={"reason": "Approved locally"},
        headers=_auth_headers(token),
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == PaymentStatus.APPROVED

    synced = client.get(f"/api/v1/payments/{created['id']}?sync=true", headers=_auth_headers(token))
    assert synced.status_code == 200, synced.text
    assert synced.json()["status"] == PaymentStatus.APPROVED
    assert sync_gw.get_calls == [created["external_id"]]

    db_session.expire_all()
    db_payment = db_session.get(Payment, payment_uuid)
    assert db_payment is not None
    assert db_payment.status == PaymentStatus.APPROVED

    # Only created + approved events exist; no invalid regression event was added
    events = list(db_session.scalars(select(PaymentEvent).where(PaymentEvent.payment_id == payment_uuid)))
    assert len(events) == 2


# ---------------------------------------------------------------------------
# Lifecycle Actions (/approve, /decline, /cancel, /refund) & Audit Trail
# ---------------------------------------------------------------------------


def test_lifecycle_approve_and_refund_record_ordered_audit_events_and_call_gateway(
    app: Any,
    client: Any,
    db_session: Session,
) -> None:
    from app.api.v1.deps import get_gateway_client
    from app.db.models import Payment, PaymentStatus

    spy = _SpyGatewayClient()
    app.dependency_overrides[get_gateway_client] = lambda: spy

    token, _user = _register_and_login(client, email="lifecycle-ok@example.com")
    created = client.post(
        "/api/v1/payments",
        json={"amount": 300.00, "method": "card"},
        headers=_auth_headers(token),
    ).json()
    payment_id = created["id"]
    external_id = created["external_id"]

    approve_resp = client.post(
        f"/api/v1/payments/{payment_id}/approve",
        json={"reason": "Risk check passed"},
        headers=_auth_headers(token),
    )
    assert approve_resp.status_code == 200, approve_resp.text
    assert approve_resp.json()["status"] == PaymentStatus.APPROVED

    refund_resp = client.post(
        f"/api/v1/payments/{payment_id}/refund",
        json={"reason": "Customer requested refund"},
        headers=_auth_headers(token),
    )
    assert refund_resp.status_code == 200, refund_resp.text
    assert refund_resp.json()["status"] == PaymentStatus.REFUNDED

    assert spy.action_calls == [
        ("approve", external_id, "Risk check passed"),
        ("refund", external_id, "Customer requested refund"),
    ]

    db_session.expire_all()
    db_payment = db_session.get(Payment, uuid.UUID(str(payment_id)))
    assert db_payment is not None
    assert db_payment.status == PaymentStatus.REFUNDED

    events_resp = client.get(f"/api/v1/payments/{payment_id}/events", headers=_auth_headers(token))
    assert events_resp.status_code == 200, events_resp.text
    events = events_resp.json()
    assert isinstance(events, list)
    assert len(events) == 3

    assert [e["event_type"] for e in events] == [
        "payment.created",
        "payment.approved",
        "payment.refunded",
    ]
    assert events[0]["previous_status"] is None
    assert events[0]["new_status"] == PaymentStatus.PENDING

    assert events[1]["previous_status"] == PaymentStatus.PENDING
    assert events[1]["new_status"] == PaymentStatus.APPROVED
    assert _event_field(events[1], "source") == "api"
    assert _event_field(events[1], "reason") == "Risk check passed"

    assert events[2]["previous_status"] == PaymentStatus.APPROVED
    assert events[2]["new_status"] == PaymentStatus.REFUNDED
    assert _event_field(events[2], "source") == "api"
    assert _event_field(events[2], "reason") == "Customer requested refund"

    # Chronological order
    created_timestamps = [datetime.fromisoformat(e["created_at"].replace("Z", "+00:00")) for e in events]
    assert created_timestamps == sorted(created_timestamps)


def test_lifecycle_action_accepts_optional_empty_body(client: Any) -> None:
    token, _user = _register_and_login(client, email="empty-body@example.com")
    created = client.post(
        "/api/v1/payments",
        json={"amount": 55.00, "method": "pix"},
        headers=_auth_headers(token),
    ).json()

    approve_resp = client.post(
        f"/api/v1/payments/{created['id']}/approve",
        headers=_auth_headers(token),
    )
    assert approve_resp.status_code == 200, approve_resp.text
    assert approve_resp.json()["status"] == "approved"


@pytest.mark.parametrize(
    ("action", "expected_status", "reason"),
    [
        ("decline", "declined", "Insufficient funds"),
        ("cancel", "cancelled", "Expired before confirmation"),
    ],
)
def test_lifecycle_decline_and_cancel_from_pending(
    app: Any,
    client: Any,
    action: str,
    expected_status: str,
    reason: str,
) -> None:
    from app.api.v1.deps import get_gateway_client

    spy = _SpyGatewayClient()
    app.dependency_overrides[get_gateway_client] = lambda: spy

    token, _user = _register_and_login(client, email=f"action-{action}@example.com")
    created = client.post(
        "/api/v1/payments",
        json={"amount": 95.00, "method": "pix"},
        headers=_auth_headers(token),
    ).json()

    resp = client.post(
        f"/api/v1/payments/{created['id']}/{action}",
        json={"reason": reason},
        headers=_auth_headers(token),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == expected_status
    assert spy.action_calls == [(action, created["external_id"], reason)]

    events = client.get(f"/api/v1/payments/{created['id']}/events", headers=_auth_headers(token)).json()
    assert len(events) == 2
    assert events[-1]["event_type"] == f"payment.{expected_status}"
    assert events[-1]["previous_status"] == "pending"
    assert events[-1]["new_status"] == expected_status
    assert _event_field(events[-1], "source") == "api"
    assert _event_field(events[-1], "reason") == reason


@pytest.mark.parametrize(
    ("setup_actions", "invalid_action", "expected_preserved_status"),
    [
        ([], "refund", "pending"),
        (["approve"], "approve", "approved"),
        (["approve"], "decline", "approved"),
        (["approve"], "cancel", "approved"),
        (["decline"], "approve", "declined"),
        (["decline"], "cancel", "declined"),
        (["decline"], "refund", "declined"),
        (["cancel"], "approve", "cancelled"),
        (["cancel"], "decline", "cancelled"),
        (["cancel"], "refund", "cancelled"),
        (["approve", "refund"], "approve", "refunded"),
        (["approve", "refund"], "decline", "refunded"),
        (["approve", "refund"], "cancel", "refunded"),
        (["approve", "refund"], "refund", "refunded"),
    ],
)
def test_invalid_lifecycle_transitions_return_409_before_calling_gateway(
    app: Any,
    client: Any,
    db_session: Session,
    setup_actions: list[str],
    invalid_action: str,
    expected_preserved_status: str,
) -> None:
    from app.api.v1.deps import get_gateway_client
    from app.db.models import Payment, PaymentEvent

    spy = _SpyGatewayClient()
    app.dependency_overrides[get_gateway_client] = lambda: spy

    token, _user = _register_and_login(client, email=f"invalid-tr-{uuid.uuid4().hex[:8]}@example.com")
    created = client.post(
        "/api/v1/payments",
        json={"amount": 180.00, "method": "card"},
        headers=_auth_headers(token),
    ).json()
    payment_id = created["id"]
    payment_uuid = uuid.UUID(str(payment_id))

    for step in setup_actions:
        step_resp = client.post(f"/api/v1/payments/{payment_id}/{step}", headers=_auth_headers(token))
        assert step_resp.status_code == 200

    # Clear recorded calls before triggering the forbidden transition
    spy.action_calls.clear()
    events_before = db_session.scalar(
        select(func.count()).select_from(PaymentEvent).where(PaymentEvent.payment_id == payment_uuid)
    )

    invalid_resp = client.post(
        f"/api/v1/payments/{payment_id}/{invalid_action}",
        json={"reason": "Should be rejected before gateway call"},
        headers=_auth_headers(token),
    )
    assert invalid_resp.status_code == 409, invalid_resp.text
    assert spy.action_calls == [], "Gateway must NOT be called when state machine rejects the transition"

    db_session.expire_all()
    db_payment = db_session.get(Payment, payment_uuid)
    assert db_payment is not None
    assert db_payment.status == expected_preserved_status

    events_after = db_session.scalar(
        select(func.count()).select_from(PaymentEvent).where(PaymentEvent.payment_id == payment_uuid)
    )
    assert events_after == events_before


def test_lifecycle_action_preserves_local_state_when_gateway_call_fails(
    app: Any,
    client: Any,
    db_session: Session,
) -> None:
    from app.api.v1.deps import get_gateway_client
    from app.db.models import Payment, PaymentEvent, PaymentStatus

    failing_gw = _FailingGatewayClient(
        GatewayTimeoutError("Gateway timed out during approval", gateway_error_code="timeout"),
        fail_on="action",
    )
    app.dependency_overrides[get_gateway_client] = lambda: failing_gw

    token, _user = _register_and_login(client, email="action-gw-fail@example.com")
    created = client.post(
        "/api/v1/payments",
        json={"amount": 210.00, "method": "pix"},
        headers=_auth_headers(token),
    ).json()
    payment_uuid = uuid.UUID(str(created["id"]))

    resp = client.post(
        f"/api/v1/payments/{created['id']}/approve",
        json={"reason": "Approval attempt"},
        headers=_auth_headers(token),
    )
    assert resp.status_code == 504, resp.text

    db_session.expire_all()
    db_payment = db_session.get(Payment, payment_uuid)
    assert db_payment is not None
    assert db_payment.status == PaymentStatus.PENDING

    event_count = db_session.scalar(
        select(func.count()).select_from(PaymentEvent).where(PaymentEvent.payment_id == payment_uuid)
    )
    assert event_count == 1


# ---------------------------------------------------------------------------
# OpenAPI / Swagger UI Contract (Payments & Global Tags)
# ---------------------------------------------------------------------------


def test_openapi_exposes_slice_3_payment_routes_organized_tags_and_no_hardcoded_secrets(
    client: Any,
    test_settings: Any,
) -> None:
    response = client.get("/openapi.json")
    assert response.status_code == 200
    schema = response.json()
    paths = schema.get("paths", {})

    expected_operations: list[tuple[str, str, str]] = [
        ("/health", "get", "Health"),
        ("/api/v1/auth/register", "post", "Authentication"),
        ("/api/v1/auth/login", "post", "Authentication"),
        ("/api/v1/auth/me", "get", "Authentication"),
        ("/api/v1/payments", "post", "Payments"),
        ("/api/v1/payments", "get", "Payments"),
        ("/api/v1/payments/{payment_id}", "get", "Payments"),
        ("/api/v1/payments/{payment_id}/events", "get", "Payments"),
        ("/api/v1/payments/{payment_id}/approve", "post", "Payments"),
        ("/api/v1/payments/{payment_id}/decline", "post", "Payments"),
        ("/api/v1/payments/{payment_id}/cancel", "post", "Payments"),
        ("/api/v1/payments/{payment_id}/refund", "post", "Payments"),
        ("/api/v1/webhooks/payments", "post", "Webhooks"),
    ]

    for path, method, expected_tag in expected_operations:
        assert path in paths, f"Missing OpenAPI path: {path}"
        assert method in paths[path], f"Missing OpenAPI operation: {method.upper()} {path}"
        operation = paths[path][method]
        assert expected_tag in operation.get("tags", []), (
            f"Expected tag {expected_tag!r} on {method.upper()} {path}, got {operation.get('tags')!r}"
        )
        assert operation.get("summary"), f"Operation {method.upper()} {path} must define a summary"

    # Payments routes must declare Bearer security and key error responses
    create_op = paths["/api/v1/payments"]["post"]
    assert create_op.get("security"), "POST /api/v1/payments must require Bearer security in OpenAPI"
    assert {"201", "401", "409", "422"}.issubset(set(create_op.get("responses", {}).keys()))

    approve_op = paths["/api/v1/payments/{payment_id}/approve"]["post"]
    assert approve_op.get("security"), "POST /api/v1/payments/{payment_id}/approve must require Bearer security"
    assert {"200", "401", "404", "409"}.issubset(set(approve_op.get("responses", {}).keys()))

    # Examples must be documented in components/schemas without leaking any literal secrets
    serialized = json.dumps(schema)
    assert "examples" in serialized or "example" in serialized
    assert "DemoPassword123!" not in serialized
    if test_settings.demo_user_password:
        assert test_settings.demo_user_password not in serialized
    assert test_settings.jwt_secret_key not in serialized
    assert test_settings.webhook_secret not in serialized


# ---------------------------------------------------------------------------
# Gateway Client Lifecycle & Cleanup Regression Tests
# ---------------------------------------------------------------------------


def test_mock_gateway_client_implements_close_and_context_manager() -> None:
    with MockJuntosSeFazGatewayClient() as gateway:
        created = gateway.create_payment(
            GatewayCreatePaymentRequest(
                amount=Decimal("49.90"),
                currency="BRL",
                method="pix",
                reference="close-contract-check",
            )
        )
        assert callable(getattr(gateway, "close", None))
        assert gateway.close() is None
        fetched = gateway.get_payment(created.id)
        assert fetched.id == created.id


@pytest.mark.parametrize("gateway_mode", ["mock", "staging"])
@pytest.mark.parametrize("raise_inside", [False, True])
def test_get_gateway_client_always_closes_client_in_finally(
    monkeypatch: pytest.MonkeyPatch,
    test_db_url: str,
    gateway_mode: str,
    raise_inside: bool,
) -> None:
    import app.api.v1.deps as deps_module
    from app.core.config import Settings

    class _CloseTrackingGateway(_SpyGatewayClient):
        def __init__(self) -> None:
            super().__init__()
            self.close_calls: int = 0

        def close(self) -> None:
            self.close_calls += 1
            super().close()

    tracking_client = _CloseTrackingGateway()
    monkeypatch.setattr(deps_module, "get_payment_gateway_client", lambda _settings=None: tracking_client)

    settings = Settings(
        _env_file=None,
        app_env="development",
        database_url=test_db_url,
        gateway_mode=gateway_mode,
        juntos_se_faz_api_token=f"tok-{secrets.token_urlsafe(12)}" if gateway_mode == "staging" else "",
    )
    dummy_request: Any = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))

    generator = deps_module.get_gateway_client(request=dummy_request, settings=settings)
    yielded = next(generator)
    assert yielded is tracking_client
    assert tracking_client.close_calls == 0

    if raise_inside:
        with pytest.raises(RuntimeError, match="simulated downstream error"):
            generator.throw(RuntimeError("simulated downstream error"))
    else:
        with pytest.raises(StopIteration):
            next(generator)

    assert tracking_client.close_calls == 1, (
        f"get_gateway_client must unconditionally call close() in finally for gateway_mode={gateway_mode!r}"
    )
