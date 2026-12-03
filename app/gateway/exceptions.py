from __future__ import annotations

from app.core.logging import redact_string


class GatewayError(Exception):
    """Base exception for payment gateway client errors."""

    default_status_code: int | None = None

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        gateway_error_code: str | None = None,
    ) -> None:
        self.message: str = redact_string(message)
        self.status_code: int | None = status_code if status_code is not None else type(self).default_status_code
        self.gateway_error_code: str | None = (
            redact_string(gateway_error_code) if gateway_error_code is not None else None
        )
        super().__init__(self.message)

    def __str__(self) -> str:
        return self.message

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}("
            f"message={self.message!r}, "
            f"status_code={self.status_code!r}, "
            f"gateway_error_code={self.gateway_error_code!r})"
        )


class GatewayBadRequestError(GatewayError):
    """Raised when the gateway rejects a malformed request (HTTP 400)."""

    default_status_code = 400


class GatewayAuthenticationError(GatewayError):
    """Raised when gateway credentials are missing or invalid (HTTP 401/403)."""

    default_status_code = 401


class GatewayNotFoundError(GatewayError):
    """Raised when a requested gateway resource or endpoint does not exist (HTTP 404)."""

    default_status_code = 404


class GatewayPayloadTooLargeError(GatewayError):
    """Raised when a request payload exceeds the 32 KB gateway limit (HTTP 413)."""

    default_status_code = 413


class GatewayValidationError(GatewayError):
    """Raised when the gateway rejects semantically invalid input (HTTP 422)."""

    default_status_code = 422


class GatewayRateLimitError(GatewayError):
    """Raised when gateway rate limits are exceeded (HTTP 429)."""

    default_status_code = 429


class GatewayServerError(GatewayError):
    """Raised when the gateway fails with an internal server error (HTTP 5xx)."""

    default_status_code = 500


class GatewayUnavailableError(GatewayError):
    """Raised when the gateway service is temporarily unavailable (HTTP 503)."""

    default_status_code = 503


class GatewayTimeoutError(GatewayError):
    """Raised when a request to the gateway times out."""

    default_status_code = None


class GatewayConnectionError(GatewayError):
    """Raised when a network or transport error prevents reaching the gateway."""

    default_status_code = None
