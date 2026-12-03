from __future__ import annotations

import json
import re
from decimal import Decimal
from typing import Any

import httpx
import pytest
import respx

BASE_URL = "https://www.juntosefaz.com.br/gateway/api/v1"
TEST_API_TOKEN = "jsf_staging_secret_token_a1b2c3d4e5f67890"
PAYMENT_ID_RE = re.compile(r"^payments_[0-9a-f]+$")


def _sample_gateway_payload(
    *,
    payment_id: str = "payments_abcdef1234567890",
    status: str = "pending",
    amount: float = 150.5,
    currency: str = "BRL",
    method: str = "card",
    reference: str = "order-001",
    description: str = "Test payment",
    name: str = "Alice Silva",
    email: str = "alice@example.com",
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": payment_id,
        "type": "payments",
        "status": status,
        "amount": amount,
        "currency": currency,
        "method": method,
        "reference": reference,
        "description": description,
        "name": name,
        "email": email,
        "metadata": metadata if metadata is not None else {"order_id": reference},
        "environment": "staging",
        "simulated": True,
        "created_at": "2026-12-03T12:00:00Z",
    }
    if method == "pix":
        payload["pix_code"] = f"SIMULATED_PIX_NOT_PAYABLE_{payment_id}"
    return payload


def _make_exact_size_payload(target_bytes: int) -> dict[str, str]:
    """Build a JSON-serializable dict whose compact UTF-8 encoding is exactly target_bytes."""
    skeleton = '{"data":""}'
    filler_len = target_bytes - len(skeleton.encode("utf-8"))
    assert filler_len >= 0
    return {"data": "a" * filler_len}


# ---------------------------------------------------------------------------
# Payload Size Guard (32 KB Limit) & Exception Hierarchy
# ---------------------------------------------------------------------------


def test_max_gateway_payload_bytes_constant_and_validate_payload_size() -> None:
    from app.gateway.base import MAX_GATEWAY_PAYLOAD_BYTES, validate_payload_size
    from app.gateway.exceptions import GatewayError, GatewayPayloadTooLargeError

    assert MAX_GATEWAY_PAYLOAD_BYTES == 32 * 1024

    small = {"amount": 100, "currency": "BRL"}
    encoded = validate_payload_size(small)
    assert isinstance(encoded, bytes)
    assert len(encoded) <= MAX_GATEWAY_PAYLOAD_BYTES
    assert json.loads(encoded.decode("utf-8")) == small

    # Exact 32 KB boundary (32768 bytes) must be accepted.
    exact_boundary = _make_exact_size_payload(MAX_GATEWAY_PAYLOAD_BYTES)
    encoded_boundary = validate_payload_size(exact_boundary)
    assert isinstance(encoded_boundary, bytes)
    assert len(encoded_boundary) <= MAX_GATEWAY_PAYLOAD_BYTES

    # 1 byte above the 32 KB boundary must fail with GatewayPayloadTooLargeError.
    oversized = _make_exact_size_payload(MAX_GATEWAY_PAYLOAD_BYTES + 1)
    with pytest.raises(GatewayPayloadTooLargeError) as exc_info:
        validate_payload_size(oversized)

    exc = exc_info.value
    assert isinstance(exc, GatewayError)
    assert exc.status_code == 413
    assert exc.gateway_error_code == "request_error"
    assert exc.message


def test_validate_payload_size_counts_utf8_bytes_not_characters() -> None:
    from app.gateway.base import MAX_GATEWAY_PAYLOAD_BYTES, validate_payload_size
    from app.gateway.exceptions import GatewayPayloadTooLargeError

    # 20,000 two-byte UTF-8 characters = 40,000 bytes (> 32768), even though len(str) < 32768.
    multibyte_payload = {"description": "é" * 20_000}
    assert len(multibyte_payload["description"]) < MAX_GATEWAY_PAYLOAD_BYTES

    with pytest.raises(GatewayPayloadTooLargeError) as exc_info:
        validate_payload_size(multibyte_payload)

    assert exc_info.value.status_code == 413


def test_gateway_exception_hierarchy_and_attributes() -> None:
    from app.gateway.exceptions import (
        GatewayAuthenticationError,
        GatewayBadRequestError,
        GatewayConnectionError,
        GatewayError,
        GatewayNotFoundError,
        GatewayPayloadTooLargeError,
        GatewayRateLimitError,
        GatewayServerError,
        GatewayTimeoutError,
        GatewayUnavailableError,
        GatewayValidationError,
    )

    subclasses = (
        GatewayBadRequestError,
        GatewayAuthenticationError,
        GatewayNotFoundError,
        GatewayPayloadTooLargeError,
        GatewayValidationError,
        GatewayRateLimitError,
        GatewayServerError,
        GatewayUnavailableError,
        GatewayTimeoutError,
        GatewayConnectionError,
    )
    for exc_cls in subclasses:
        assert issubclass(exc_cls, GatewayError)
        assert issubclass(exc_cls, Exception)

    err = GatewayAuthenticationError(
        message="Invalid API token",
        status_code=401,
        gateway_error_code="invalid_token",
    )
    assert err.status_code == 401
    assert err.gateway_error_code == "invalid_token"
    assert err.message == "Invalid API token"


# ---------------------------------------------------------------------------
# JuntosSeFazGatewayClient (Staging HTTP Client via respx) — All 6 Endpoints
# ---------------------------------------------------------------------------


def test_juntosefaz_create_payment_card_sends_expected_request_and_parses_response() -> None:
    from app.gateway.base import GatewayCreatePaymentRequest, GatewayPaymentResponse
    from app.gateway.juntosefaz_client import JuntosSeFazGatewayClient

    response_data = _sample_gateway_payload(
        payment_id="payments_112233aabbcc",
        status="pending",
        amount=150.5,
        method="card",
        reference="order-card-1",
    )

    with respx.mock(assert_all_called=True) as respx_mock:
        route = respx_mock.post(f"{BASE_URL}/payments").mock(
            return_value=httpx.Response(201, json=response_data),
        )

        client = JuntosSeFazGatewayClient(base_url=BASE_URL, api_token=TEST_API_TOKEN, timeout=10.0)
        request = GatewayCreatePaymentRequest(
            amount=Decimal("150.50"),
            currency="BRL",
            method="card",
            reference="order-card-1",
            description="Test payment",
            name="Alice Silva",
            email="alice@example.com",
            metadata={"order_id": "order-card-1"},
        )
        result = client.create_payment(request)

    assert route.called
    sent_request = route.calls.last.request
    assert sent_request.method == "POST"
    assert str(sent_request.url) == f"{BASE_URL}/payments"
    assert sent_request.headers["Authorization"] == f"Bearer {TEST_API_TOKEN}"
    assert sent_request.headers["Content-Type"].startswith("application/json")

    sent_body = json.loads(sent_request.content.decode("utf-8"))
    assert Decimal(str(sent_body["amount"])) == Decimal("150.50")
    assert sent_body["currency"] == "BRL"
    assert sent_body["method"] == "card"
    assert sent_body["reference"] == "order-card-1"
    assert sent_body["description"] == "Test payment"
    assert sent_body["name"] == "Alice Silva"
    assert sent_body["email"] == "alice@example.com"
    assert sent_body["metadata"] == {"order_id": "order-card-1"}

    assert isinstance(result, GatewayPaymentResponse)
    assert result.id == "payments_112233aabbcc"
    assert result.type == "payments"
    assert result.status == "pending"
    assert result.environment == "staging"
    assert result.simulated is True
    assert result.created_at is not None
    assert result.pix_code is None


def test_juntosefaz_create_payment_pix_returns_simulated_pix_code() -> None:
    from app.gateway.base import GatewayCreatePaymentRequest, GatewayPaymentResponse
    from app.gateway.juntosefaz_client import JuntosSeFazGatewayClient

    payment_id = "payments_deadbeef00112233"
    response_data = _sample_gateway_payload(
        payment_id=payment_id,
        status="pending",
        amount=99.0,
        method="pix",
        reference="order-pix-1",
    )

    with respx.mock(assert_all_called=True) as respx_mock:
        route = respx_mock.post(f"{BASE_URL}/payments").mock(
            return_value=httpx.Response(201, json=response_data),
        )

        client = JuntosSeFazGatewayClient(base_url=f"{BASE_URL}/", api_token=TEST_API_TOKEN)
        request = GatewayCreatePaymentRequest(
            amount=Decimal("99.00"),
            currency="BRL",
            method="pix",
            reference="order-pix-1",
            name="Bob Souza",
            email="bob@example.com",
        )
        result = client.create_payment(request)

    assert route.called
    sent_request = route.calls.last.request
    assert str(sent_request.url) == f"{BASE_URL}/payments"
    assert sent_request.headers["Authorization"] == f"Bearer {TEST_API_TOKEN}"
    sent_body = json.loads(sent_request.content.decode("utf-8"))
    assert sent_body["method"] == "pix"

    assert isinstance(result, GatewayPaymentResponse)
    assert result.id == payment_id
    assert result.pix_code == f"SIMULATED_PIX_NOT_PAYABLE_{payment_id}"
    assert result.environment == "staging"
    assert result.simulated is True


def test_juntosefaz_get_payment_fetches_by_id_with_bearer_header() -> None:
    from app.gateway.base import GatewayPaymentResponse
    from app.gateway.juntosefaz_client import JuntosSeFazGatewayClient

    payment_id = "payments_998877665544"
    response_data = _sample_gateway_payload(payment_id=payment_id, status="approved", method="pix")

    with respx.mock(assert_all_called=True) as respx_mock:
        route = respx_mock.get(f"{BASE_URL}/payments/{payment_id}").mock(
            return_value=httpx.Response(200, json=response_data),
        )

        client = JuntosSeFazGatewayClient(base_url=BASE_URL, api_token=TEST_API_TOKEN)
        result = client.get_payment(payment_id)

    assert route.called
    sent_request = route.calls.last.request
    assert sent_request.method == "GET"
    assert str(sent_request.url) == f"{BASE_URL}/payments/{payment_id}"
    assert sent_request.headers["Authorization"] == f"Bearer {TEST_API_TOKEN}"

    assert isinstance(result, GatewayPaymentResponse)
    assert result.id == payment_id
    assert result.status == "approved"
    assert result.pix_code == f"SIMULATED_PIX_NOT_PAYABLE_{payment_id}"


@pytest.mark.parametrize(
    ("method_name", "endpoint_action", "expected_status", "reason"),
    [
        ("approve_payment", "approve", "approved", "Manual approval"),
        ("decline_payment", "decline", "declined", "Insufficient balance"),
        ("cancel_payment", "cancel", "cancelled", "Customer requested cancellation"),
        ("refund_payment", "refund", "refunded", "Duplicate charge"),
    ],
)
def test_juntosefaz_payment_lifecycle_actions_send_exact_endpoint_and_reason(
    method_name: str,
    endpoint_action: str,
    expected_status: str,
    reason: str,
) -> None:
    from app.gateway.base import GatewayPaymentResponse
    from app.gateway.juntosefaz_client import JuntosSeFazGatewayClient

    payment_id = "payments_cafe01234567"
    response_data = _sample_gateway_payload(payment_id=payment_id, status=expected_status)

    with respx.mock(assert_all_called=True) as respx_mock:
        route = respx_mock.post(f"{BASE_URL}/payments/{payment_id}/{endpoint_action}").mock(
            return_value=httpx.Response(200, json=response_data),
        )

        client = JuntosSeFazGatewayClient(base_url=BASE_URL, api_token=TEST_API_TOKEN)
        action_fn = getattr(client, method_name)
        result = action_fn(payment_id, reason=reason)

    assert route.called
    sent_request = route.calls.last.request
    assert sent_request.method == "POST"
    assert str(sent_request.url) == f"{BASE_URL}/payments/{payment_id}/{endpoint_action}"
    assert sent_request.headers["Authorization"] == f"Bearer {TEST_API_TOKEN}"
    assert sent_request.headers["Content-Type"].startswith("application/json")

    sent_body = json.loads(sent_request.content.decode("utf-8"))
    assert sent_body == {"reason": reason}

    assert isinstance(result, GatewayPaymentResponse)
    assert result.id == payment_id
    assert result.status == expected_status


# ---------------------------------------------------------------------------
# JuntosSeFazGatewayClient — Complete HTTP & Network Error Matrix
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status_code", "error_body", "expected_error_code", "exc_name"),
    [
        (400, {"error": "request_error"}, "request_error", "GatewayBadRequestError"),
        (401, {"error": "invalid_token"}, "invalid_token", "GatewayAuthenticationError"),
        (404, {"error": "endpoint_not_found"}, "endpoint_not_found", "GatewayNotFoundError"),
        (413, {"error": "request_error"}, "request_error", "GatewayPayloadTooLargeError"),
        (422, {"error": "invalid_amount"}, "invalid_amount", "GatewayValidationError"),
        (429, {"error": "rate_limit_exceeded"}, "rate_limit_exceeded", "GatewayRateLimitError"),
        (500, {"error": "request_error"}, "request_error", "GatewayServerError"),
        (503, {"error": "sandbox_unavailable"}, "sandbox_unavailable", "GatewayUnavailableError"),
    ],
)
def test_juntosefaz_maps_documented_http_errors_to_typed_exceptions(
    status_code: int,
    error_body: dict[str, Any],
    expected_error_code: str,
    exc_name: str,
) -> None:
    import app.gateway.exceptions as gateway_exceptions
    from app.gateway.base import GatewayCreatePaymentRequest
    from app.gateway.juntosefaz_client import JuntosSeFazGatewayClient

    expected_exc_cls = getattr(gateway_exceptions, exc_name)

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.post(f"{BASE_URL}/payments").mock(
            return_value=httpx.Response(status_code, json=error_body),
        )

        client = JuntosSeFazGatewayClient(base_url=BASE_URL, api_token=TEST_API_TOKEN)
        request = GatewayCreatePaymentRequest(amount=Decimal("50.00"), currency="BRL", method="pix")

        with pytest.raises(expected_exc_cls) as exc_info:
            client.create_payment(request)

    exc = exc_info.value
    assert isinstance(exc, gateway_exceptions.GatewayError)
    assert exc.status_code == status_code
    assert exc.gateway_error_code == expected_error_code
    assert exc.message


@pytest.mark.parametrize(
    ("status_code", "raw_text", "content_type", "exc_name"),
    [
        (500, "<html><body>Internal Server Error</body></html>", "text/html", "GatewayServerError"),
        (503, "Service Temporarily Unavailable", "text/plain", "GatewayUnavailableError"),
        (429, "Too Many Requests", "text/plain", "GatewayRateLimitError"),
        (400, "Bad Request (malformed upstream proxy)", "text/plain", "GatewayBadRequestError"),
    ],
)
def test_juntosefaz_handles_non_json_error_bodies_gracefully(
    status_code: int,
    raw_text: str,
    content_type: str,
    exc_name: str,
) -> None:
    import app.gateway.exceptions as gateway_exceptions
    from app.gateway.juntosefaz_client import JuntosSeFazGatewayClient

    expected_exc_cls = getattr(gateway_exceptions, exc_name)

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{BASE_URL}/payments/payments_123456").mock(
            return_value=httpx.Response(
                status_code,
                text=raw_text,
                headers={"Content-Type": content_type},
            ),
        )

        client = JuntosSeFazGatewayClient(base_url=BASE_URL, api_token=TEST_API_TOKEN)

        with pytest.raises(expected_exc_cls) as exc_info:
            client.get_payment("payments_123456")

    exc = exc_info.value
    assert isinstance(exc, gateway_exceptions.GatewayError)
    assert exc.status_code == status_code
    assert exc.message


def test_juntosefaz_maps_timeout_exception_to_gateway_timeout_error() -> None:
    from app.gateway.exceptions import GatewayError, GatewayTimeoutError
    from app.gateway.juntosefaz_client import JuntosSeFazGatewayClient

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{BASE_URL}/payments/payments_timeout").mock(
            side_effect=httpx.ReadTimeout("Read timed out"),
        )

        client = JuntosSeFazGatewayClient(base_url=BASE_URL, api_token=TEST_API_TOKEN, timeout=1.5)
        with pytest.raises(GatewayTimeoutError) as exc_info:
            client.get_payment("payments_timeout")

    exc = exc_info.value
    assert isinstance(exc, GatewayError)
    assert exc.status_code is None
    assert exc.message
    assert TEST_API_TOKEN not in str(exc)
    assert TEST_API_TOKEN not in repr(exc)


def test_juntosefaz_maps_connect_error_to_gateway_connection_error() -> None:
    from app.gateway.exceptions import GatewayConnectionError, GatewayError
    from app.gateway.juntosefaz_client import JuntosSeFazGatewayClient

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{BASE_URL}/payments/payments_conn").mock(
            side_effect=httpx.ConnectError("Connection refused"),
        )

        client = JuntosSeFazGatewayClient(base_url=BASE_URL, api_token=TEST_API_TOKEN)
        with pytest.raises(GatewayConnectionError) as exc_info:
            client.get_payment("payments_conn")

    exc = exc_info.value
    assert isinstance(exc, GatewayError)
    assert exc.status_code is None
    assert exc.message
    assert TEST_API_TOKEN not in str(exc)
    assert TEST_API_TOKEN not in repr(exc)


def test_juntosefaz_blocks_oversized_payload_locally_without_sending_http_request() -> None:
    from app.gateway.base import MAX_GATEWAY_PAYLOAD_BYTES, GatewayCreatePaymentRequest
    from app.gateway.exceptions import GatewayPayloadTooLargeError
    from app.gateway.juntosefaz_client import JuntosSeFazGatewayClient

    oversized_request = GatewayCreatePaymentRequest(
        amount=Decimal("100.00"),
        currency="BRL",
        method="card",
        metadata={"blob": "x" * (MAX_GATEWAY_PAYLOAD_BYTES + 100)},
    )

    with respx.mock(assert_all_called=False) as respx_mock:
        route = respx_mock.post(f"{BASE_URL}/payments").mock(
            return_value=httpx.Response(201, json=_sample_gateway_payload()),
        )

        client = JuntosSeFazGatewayClient(base_url=BASE_URL, api_token=TEST_API_TOKEN)
        with pytest.raises(GatewayPayloadTooLargeError) as exc_info:
            client.create_payment(oversized_request)

    assert not route.called
    assert len(respx_mock.calls) == 0
    assert exc_info.value.status_code == 413
    assert exc_info.value.gateway_error_code == "request_error"


def test_juntosefaz_blocks_oversized_action_reason_locally_without_http_request() -> None:
    from app.gateway.base import MAX_GATEWAY_PAYLOAD_BYTES
    from app.gateway.exceptions import GatewayPayloadTooLargeError
    from app.gateway.juntosefaz_client import JuntosSeFazGatewayClient

    oversized_reason = "r" * (MAX_GATEWAY_PAYLOAD_BYTES + 64)

    with respx.mock(assert_all_called=False) as respx_mock:
        route = respx_mock.post(f"{BASE_URL}/payments/payments_abc/cancel").mock(
            return_value=httpx.Response(200, json=_sample_gateway_payload(status="cancelled")),
        )

        client = JuntosSeFazGatewayClient(base_url=BASE_URL, api_token=TEST_API_TOKEN)
        with pytest.raises(GatewayPayloadTooLargeError):
            client.cancel_payment("payments_abc", reason=oversized_reason)

    assert not route.called
    assert len(respx_mock.calls) == 0


@pytest.mark.parametrize(
    ("status_code", "error_body", "exc_name"),
    [
        (401, {"error": "invalid_token"}, "GatewayAuthenticationError"),
        (500, {"error": "request_error"}, "GatewayServerError"),
    ],
)
def test_juntosefaz_never_leaks_bearer_token_in_exceptions_or_client_repr(
    status_code: int,
    error_body: dict[str, Any],
    exc_name: str,
) -> None:
    import app.gateway.exceptions as gateway_exceptions
    from app.gateway.juntosefaz_client import JuntosSeFazGatewayClient

    expected_exc_cls = getattr(gateway_exceptions, exc_name)

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{BASE_URL}/payments/payments_secret_check").mock(
            return_value=httpx.Response(status_code, json=error_body),
        )

        client = JuntosSeFazGatewayClient(base_url=BASE_URL, api_token=TEST_API_TOKEN)
        assert TEST_API_TOKEN not in repr(client)

        with pytest.raises(expected_exc_cls) as exc_info:
            client.get_payment("payments_secret_check")

    exc = exc_info.value
    assert TEST_API_TOKEN not in str(exc)
    assert TEST_API_TOKEN not in repr(exc)
    assert TEST_API_TOKEN not in (exc.message or "")
    assert TEST_API_TOKEN not in (exc.gateway_error_code or "")


# ---------------------------------------------------------------------------
# MockJuntosSeFazGatewayClient — Contractual Parity with Official API
# ---------------------------------------------------------------------------


def test_mock_gateway_create_payment_pix_and_card_contractual_parity() -> None:
    from app.gateway.base import GatewayCreatePaymentRequest, GatewayPaymentResponse
    from app.gateway.mock_client import MockJuntosSeFazGatewayClient

    client = MockJuntosSeFazGatewayClient()

    pix_payment = client.create_payment(
        GatewayCreatePaymentRequest(
            amount=Decimal("250.00"),
            currency="BRL",
            method="pix",
            reference="ref-pix-1",
            description="PIX order",
            name="Carla Mendes",
            email="carla@example.com",
            metadata={"source": "unit-test"},
        )
    )
    assert isinstance(pix_payment, GatewayPaymentResponse)
    assert PAYMENT_ID_RE.fullmatch(pix_payment.id), f"Unexpected mock payment id format: {pix_payment.id!r}"
    assert pix_payment.type == "payments"
    assert pix_payment.status == "pending"
    assert pix_payment.environment == "staging"
    assert pix_payment.simulated is True
    assert pix_payment.created_at is not None
    assert pix_payment.pix_code == f"SIMULATED_PIX_NOT_PAYABLE_{pix_payment.id}"

    card_payment = client.create_payment(
        GatewayCreatePaymentRequest(
            amount=Decimal("120.50"),
            currency="BRL",
            method="card",
            reference="ref-card-1",
        )
    )
    assert isinstance(card_payment, GatewayPaymentResponse)
    assert PAYMENT_ID_RE.fullmatch(card_payment.id), f"Unexpected mock payment id format: {card_payment.id!r}"
    assert card_payment.id != pix_payment.id
    assert card_payment.type == "payments"
    assert card_payment.status == "pending"
    assert card_payment.environment == "staging"
    assert card_payment.simulated is True
    assert card_payment.created_at is not None
    assert card_payment.pix_code is None

    fetched_pix = client.get_payment(pix_payment.id)
    assert fetched_pix.id == pix_payment.id
    assert fetched_pix.pix_code == pix_payment.pix_code
    assert fetched_pix.status == "pending"


def test_mock_gateway_supports_approve_decline_cancel_and_refund_actions() -> None:
    from app.gateway.base import GatewayCreatePaymentRequest
    from app.gateway.mock_client import MockJuntosSeFazGatewayClient

    client = MockJuntosSeFazGatewayClient()

    # Approve -> Refund
    payment_approve = client.create_payment(
        GatewayCreatePaymentRequest(amount=Decimal("100.00"), currency="BRL", method="pix")
    )
    approved = client.approve_payment(payment_approve.id, reason="Confirmed")
    assert approved.id == payment_approve.id
    assert approved.status == "approved"
    assert approved.environment == "staging"
    assert approved.simulated is True
    assert client.get_payment(payment_approve.id).status == "approved"

    refunded = client.refund_payment(payment_approve.id, reason="Customer refund")
    assert refunded.id == payment_approve.id
    assert refunded.status == "refunded"
    assert client.get_payment(payment_approve.id).status == "refunded"

    # Decline
    payment_decline = client.create_payment(
        GatewayCreatePaymentRequest(amount=Decimal("75.00"), currency="BRL", method="card")
    )
    declined = client.decline_payment(payment_decline.id, reason="Risk check")
    assert declined.id == payment_decline.id
    assert declined.status == "declined"
    assert client.get_payment(payment_decline.id).status == "declined"

    # Cancel (strictly two 'l's: "cancelled")
    payment_cancel = client.create_payment(
        GatewayCreatePaymentRequest(amount=Decimal("50.00"), currency="BRL", method="pix")
    )
    cancelled = client.cancel_payment(payment_cancel.id, reason="Expired")
    assert cancelled.id == payment_cancel.id
    assert cancelled.status == "cancelled"
    assert client.get_payment(payment_cancel.id).status == "cancelled"


def test_mock_gateway_raises_not_found_for_unknown_payment_id() -> None:
    from app.gateway.exceptions import GatewayNotFoundError
    from app.gateway.mock_client import MockJuntosSeFazGatewayClient

    client = MockJuntosSeFazGatewayClient()

    with pytest.raises(GatewayNotFoundError) as exc_info:
        client.get_payment("payments_doesnotexist")

    assert exc_info.value.status_code == 404

    for action_name in ("approve_payment", "decline_payment", "cancel_payment", "refund_payment"):
        with pytest.raises(GatewayNotFoundError) as action_exc:
            getattr(client, action_name)("payments_doesnotexist", reason="test")
        assert action_exc.value.status_code == 404


@pytest.mark.parametrize("invalid_amount", [Decimal("0"), Decimal("0.00"), Decimal("-1"), Decimal("-99.95")])
def test_mock_gateway_rejects_non_positive_amount_with_validation_error(invalid_amount: Decimal) -> None:
    from app.gateway.base import GatewayCreatePaymentRequest
    from app.gateway.exceptions import GatewayValidationError
    from app.gateway.mock_client import MockJuntosSeFazGatewayClient

    client = MockJuntosSeFazGatewayClient()
    request = GatewayCreatePaymentRequest(amount=invalid_amount, currency="BRL", method="pix")

    with pytest.raises(GatewayValidationError) as exc_info:
        client.create_payment(request)

    assert exc_info.value.status_code == 422
    assert exc_info.value.gateway_error_code == "invalid_amount"


def test_mock_gateway_rejects_payload_exceeding_32kb() -> None:
    from app.gateway.base import MAX_GATEWAY_PAYLOAD_BYTES, GatewayCreatePaymentRequest
    from app.gateway.exceptions import GatewayPayloadTooLargeError
    from app.gateway.mock_client import MockJuntosSeFazGatewayClient

    client = MockJuntosSeFazGatewayClient()
    oversized_request = GatewayCreatePaymentRequest(
        amount=Decimal("100.00"),
        currency="BRL",
        method="card",
        metadata={"large": "z" * (MAX_GATEWAY_PAYLOAD_BYTES + 128)},
    )

    with pytest.raises(GatewayPayloadTooLargeError) as exc_info:
        client.create_payment(oversized_request)

    assert exc_info.value.status_code == 413
    assert exc_info.value.gateway_error_code == "request_error"


# ---------------------------------------------------------------------------
# Gateway Factory — get_payment_gateway_client(settings)
# ---------------------------------------------------------------------------


def test_payment_gateway_client_protocol_contract_methods_exist() -> None:
    from app.gateway.base import PaymentGatewayClient
    from app.gateway.juntosefaz_client import JuntosSeFazGatewayClient
    from app.gateway.mock_client import MockJuntosSeFazGatewayClient

    required_methods = (
        "create_payment",
        "get_payment",
        "approve_payment",
        "decline_payment",
        "cancel_payment",
        "refund_payment",
    )
    for method_name in required_methods:
        assert hasattr(PaymentGatewayClient, method_name)
        assert callable(getattr(JuntosSeFazGatewayClient, method_name, None))
        assert callable(getattr(MockJuntosSeFazGatewayClient, method_name, None))


def _make_gateway_settings(
    monkeypatch: pytest.MonkeyPatch,
    *,
    gateway_mode: str,
    api_token: str = "",
) -> Any:
    from app.core.config import Settings

    monkeypatch.delenv("GATEWAY_MODE", raising=False)
    monkeypatch.delenv("JUNTOS_SE_FAZ_API_TOKEN", raising=False)

    return Settings(
        _env_file=None,
        app_env="development",
        gateway_mode=gateway_mode,
        juntos_se_faz_base_url=BASE_URL,
        juntos_se_faz_api_token=api_token,
    )


def test_factory_returns_mock_client_when_gateway_mode_is_mock(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.gateway import get_payment_gateway_client
    from app.gateway.mock_client import MockJuntosSeFazGatewayClient

    settings = _make_gateway_settings(monkeypatch, gateway_mode="mock")
    client = get_payment_gateway_client(settings)

    assert isinstance(client, MockJuntosSeFazGatewayClient)


def test_factory_returns_staging_client_when_gateway_mode_is_staging_with_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.gateway import get_payment_gateway_client
    from app.gateway.juntosefaz_client import JuntosSeFazGatewayClient

    settings = _make_gateway_settings(monkeypatch, gateway_mode="staging", api_token=TEST_API_TOKEN)
    client = get_payment_gateway_client(settings)

    assert isinstance(client, JuntosSeFazGatewayClient)


@pytest.mark.parametrize("missing_token", ["", "   "])
def test_factory_fails_explicitly_in_staging_mode_when_api_token_is_missing(
    monkeypatch: pytest.MonkeyPatch,
    missing_token: str,
) -> None:
    from app.gateway import get_payment_gateway_client
    from app.gateway.exceptions import GatewayError

    settings = _make_gateway_settings(monkeypatch, gateway_mode="staging", api_token=missing_token)

    with pytest.raises((ValueError, GatewayError)):
        get_payment_gateway_client(settings)


# ---------------------------------------------------------------------------
# Gateway Payment ID Validation & Path Traversal Protection
# ---------------------------------------------------------------------------

VALID_GATEWAY_PAYMENT_IDS: tuple[str, ...] = (
    "payments_abc123",
    "pay-01_ABC",
    "a" * 128,
)

INVALID_GATEWAY_PAYMENT_IDS: tuple[str, ...] = (
    ".",
    "..",
    "../admin",
    "payments/123",
    "payments\\123",
    "pay?foo=1",
    "pay#frag",
    "pay%2f1",
    "",
    "   ",
    "pay 123",
    "pay\n123",
    "a" * 129,
)

ID_BASED_GATEWAY_METHODS: tuple[str, ...] = (
    "get_payment",
    "approve_payment",
    "decline_payment",
    "cancel_payment",
    "refund_payment",
)


@pytest.mark.parametrize("valid_payment_id", VALID_GATEWAY_PAYMENT_IDS)
def test_validate_gateway_payment_id_accepts_valid_identifiers(valid_payment_id: str) -> None:
    from app.gateway.base import validate_gateway_payment_id

    assert validate_gateway_payment_id(valid_payment_id) == valid_payment_id


@pytest.mark.parametrize("invalid_payment_id", INVALID_GATEWAY_PAYMENT_IDS)
def test_validate_gateway_payment_id_rejects_invalid_and_path_traversal_ids(invalid_payment_id: str) -> None:
    from app.gateway.base import validate_gateway_payment_id
    from app.gateway.exceptions import GatewayBadRequestError

    with pytest.raises(GatewayBadRequestError) as exc_info:
        validate_gateway_payment_id(invalid_payment_id)

    exc = exc_info.value
    assert exc.status_code == 400
    assert exc.gateway_error_code == "invalid_payment_id"
    assert exc.message


@pytest.mark.parametrize("valid_payment_id", ("payments_abc123", "pay-01_ABC"))
def test_juntosefaz_accepts_valid_payment_ids_in_get_payment(valid_payment_id: str) -> None:
    from app.gateway.juntosefaz_client import JuntosSeFazGatewayClient

    response_data = _sample_gateway_payload(payment_id=valid_payment_id, status="pending")

    with respx.mock(assert_all_called=True) as respx_mock:
        route = respx_mock.get(f"{BASE_URL}/payments/{valid_payment_id}").mock(
            return_value=httpx.Response(200, json=response_data),
        )

        with JuntosSeFazGatewayClient(base_url=BASE_URL, api_token=TEST_API_TOKEN) as client:
            result = client.get_payment(valid_payment_id)

    assert route.called
    assert result.id == valid_payment_id


@pytest.mark.parametrize("invalid_payment_id", INVALID_GATEWAY_PAYMENT_IDS)
def test_juntosefaz_rejects_invalid_payment_id_before_http_request_for_all_id_methods(
    invalid_payment_id: str,
) -> None:
    from app.gateway.exceptions import GatewayBadRequestError
    from app.gateway.juntosefaz_client import JuntosSeFazGatewayClient

    with respx.mock(assert_all_called=False) as respx_mock:
        respx_mock.route(url__startswith=BASE_URL).mock(
            return_value=httpx.Response(200, json=_sample_gateway_payload()),
        )

        with JuntosSeFazGatewayClient(base_url=BASE_URL, api_token=TEST_API_TOKEN) as client:
            for method_name in ID_BASED_GATEWAY_METHODS:
                method = getattr(client, method_name)
                with pytest.raises(GatewayBadRequestError) as exc_info:
                    if method_name == "get_payment":
                        method(invalid_payment_id)
                    else:
                        method(invalid_payment_id, reason="validation check")

                exc = exc_info.value
                assert exc.status_code == 400
                assert exc.gateway_error_code == "invalid_payment_id"

    assert len(respx_mock.calls) == 0


@pytest.mark.parametrize("invalid_payment_id", INVALID_GATEWAY_PAYMENT_IDS)
def test_mock_gateway_rejects_invalid_payment_id_for_all_id_methods(invalid_payment_id: str) -> None:
    from app.gateway.exceptions import GatewayBadRequestError
    from app.gateway.mock_client import MockJuntosSeFazGatewayClient

    client = MockJuntosSeFazGatewayClient()

    for method_name in ID_BASED_GATEWAY_METHODS:
        method = getattr(client, method_name)
        with pytest.raises(GatewayBadRequestError) as exc_info:
            if method_name == "get_payment":
                method(invalid_payment_id)
            else:
                method(invalid_payment_id, reason="validation check")

        exc = exc_info.value
        assert exc.status_code == 400
        assert exc.gateway_error_code == "invalid_payment_id"
