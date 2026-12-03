from __future__ import annotations

import logging
from types import TracebackType
from typing import Any

import httpx
from pydantic import ValidationError

from app.core.logging import REDACTED_PLACEHOLDER, redact_string
from app.gateway.base import (
    GatewayCreatePaymentRequest,
    GatewayPaymentResponse,
    validate_gateway_payment_id,
    validate_payload_size,
)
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

logger = logging.getLogger(__name__)

_HTTP_ERROR_MAP: dict[int, type[GatewayError]] = {
    400: GatewayBadRequestError,
    401: GatewayAuthenticationError,
    403: GatewayAuthenticationError,
    404: GatewayNotFoundError,
    413: GatewayPayloadTooLargeError,
    422: GatewayValidationError,
    429: GatewayRateLimitError,
    500: GatewayServerError,
    503: GatewayUnavailableError,
}


class JuntosSeFazGatewayClient:
    """HTTP adapter for the Juntos Se Faz staging payments gateway."""

    def __init__(
        self,
        base_url: str,
        api_token: str,
        timeout: float = 15.0,
        *,
        http_client: httpx.Client | None = None,
    ) -> None:
        cleaned_url = base_url.strip().rstrip("/")
        if not cleaned_url:
            raise ValueError("Gateway base_url must not be empty.")
        cleaned_token = api_token.strip()
        if not cleaned_token:
            raise ValueError("Gateway api_token must not be empty.")

        self._base_url: str = cleaned_url
        self._api_token: str = cleaned_token
        self._timeout: float = timeout
        self._owns_client: bool = http_client is None
        self._client: httpx.Client = http_client if http_client is not None else httpx.Client(timeout=timeout)

    def __repr__(self) -> str:
        return f"{type(self).__name__}(base_url={self._base_url!r}, timeout={self._timeout!r})"

    def __enter__(self) -> JuntosSeFazGatewayClient:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying HTTP client when owned by this adapter."""
        if self._owns_client:
            self._client.close()

    def _sanitize(self, text: str) -> str:
        scrubbed = text.replace(self._api_token, REDACTED_PLACEHOLDER) if self._api_token else text
        return redact_string(scrubbed)

    def _build_headers(self, *, has_body: bool) -> dict[str, str]:
        headers: dict[str, str] = {
            "Authorization": f"Bearer {self._api_token}",
            "Accept": "application/json",
        }
        if has_body:
            headers["Content-Type"] = "application/json"
        return headers

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> GatewayPaymentResponse:
        content: bytes | None = None
        if payload is not None:
            content = validate_payload_size(payload)

        url = f"{self._base_url}{path}"
        headers = self._build_headers(has_body=content is not None)

        try:
            response = self._client.request(
                method=method,
                url=url,
                headers=headers,
                content=content,
            )
        except httpx.TimeoutException as exc:
            logger.warning(
                "Gateway request timed out",
                extra={"gateway_method": method, "gateway_path": path},
            )
            raise GatewayTimeoutError(
                message=self._sanitize(f"Gateway request timed out: {exc}"),
                status_code=None,
                gateway_error_code="timeout",
            ) from exc
        except httpx.RequestError as exc:
            logger.warning(
                "Gateway connection error",
                extra={"gateway_method": method, "gateway_path": path},
            )
            raise GatewayConnectionError(
                message=self._sanitize(f"Gateway connection error: {exc}"),
                status_code=None,
                gateway_error_code="connection_error",
            ) from exc

        if response.status_code >= 400:
            self._raise_for_error_response(response, method=method, path=path)

        return self._parse_payment_response(response)

    def _raise_for_error_response(self, response: httpx.Response, *, method: str, path: str) -> None:
        status_code = response.status_code
        error_code: str | None = None
        message: str = f"Gateway returned HTTP {status_code}"

        try:
            parsed: Any = response.json()
        except ValueError:
            parsed = None

        if isinstance(parsed, dict):
            raw_code = parsed.get("error") or parsed.get("code")
            if isinstance(raw_code, str) and raw_code.strip():
                error_code = self._sanitize(raw_code.strip())
            raw_message = parsed.get("message") or parsed.get("detail") or raw_code
            if isinstance(raw_message, str) and raw_message.strip():
                message = self._sanitize(raw_message.strip())
        else:
            raw_text = response.text.strip()
            if raw_text:
                message = self._sanitize(raw_text[:300])

        logger.warning(
            "Gateway returned error response",
            extra={
                "gateway_method": method,
                "gateway_path": path,
                "status_code": status_code,
                "gateway_error_code": error_code,
            },
        )

        exc_cls = _HTTP_ERROR_MAP.get(status_code)
        if exc_cls is None:
            exc_cls = GatewayServerError if status_code >= 500 else GatewayBadRequestError

        raise exc_cls(
            message=message,
            status_code=status_code,
            gateway_error_code=error_code,
        )

    def _parse_payment_response(self, response: httpx.Response) -> GatewayPaymentResponse:
        try:
            data: Any = response.json()
        except ValueError as exc:
            raise GatewayServerError(
                message=self._sanitize("Gateway returned a non-JSON success response."),
                status_code=response.status_code,
                gateway_error_code="invalid_response",
            ) from exc

        try:
            return GatewayPaymentResponse.model_validate(data)
        except ValidationError as exc:
            raise GatewayServerError(
                message=self._sanitize(f"Gateway returned an unexpected response schema: {exc}"),
                status_code=response.status_code,
                gateway_error_code="invalid_response",
            ) from exc

    def _perform_action(
        self,
        payment_id: str,
        action: str,
        reason: str | None = None,
    ) -> GatewayPaymentResponse:
        validated_id = validate_gateway_payment_id(payment_id)
        body: dict[str, Any] = {"reason": reason} if reason is not None else {}
        return self._request("POST", f"/payments/{validated_id}/{action}", payload=body)

    def create_payment(self, request: GatewayCreatePaymentRequest) -> GatewayPaymentResponse:
        """Create a payment via POST /payments."""
        return self._request("POST", "/payments", payload=request.to_gateway_payload())

    def get_payment(self, payment_id: str) -> GatewayPaymentResponse:
        """Retrieve a payment via GET /payments/{id}."""
        validated_id = validate_gateway_payment_id(payment_id)
        return self._request("GET", f"/payments/{validated_id}")

    def approve_payment(self, payment_id: str, reason: str | None = None) -> GatewayPaymentResponse:
        """Approve a payment via POST /payments/{id}/approve."""
        return self._perform_action(payment_id, "approve", reason=reason)

    def decline_payment(self, payment_id: str, reason: str | None = None) -> GatewayPaymentResponse:
        """Decline a payment via POST /payments/{id}/decline."""
        return self._perform_action(payment_id, "decline", reason=reason)

    def cancel_payment(self, payment_id: str, reason: str | None = None) -> GatewayPaymentResponse:
        """Cancel a payment via POST /payments/{id}/cancel."""
        return self._perform_action(payment_id, "cancel", reason=reason)

    def refund_payment(self, payment_id: str, reason: str | None = None) -> GatewayPaymentResponse:
        """Refund a payment via POST /payments/{id}/refund."""
        return self._perform_action(payment_id, "refund", reason=reason)
