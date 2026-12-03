"""Payment gateway adapters, contracts, exceptions, and factory."""

from app.gateway.base import (
    MAX_GATEWAY_PAYLOAD_BYTES,
    GatewayCreatePaymentRequest,
    GatewayPaymentResponse,
    PaymentGatewayClient,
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
from app.gateway.factory import get_payment_gateway_client
from app.gateway.juntosefaz_client import JuntosSeFazGatewayClient
from app.gateway.mock_client import MockJuntosSeFazGatewayClient

__all__ = [
    "GatewayAuthenticationError",
    "GatewayBadRequestError",
    "GatewayConnectionError",
    "GatewayCreatePaymentRequest",
    "GatewayError",
    "GatewayNotFoundError",
    "GatewayPayloadTooLargeError",
    "GatewayPaymentResponse",
    "GatewayRateLimitError",
    "GatewayServerError",
    "GatewayTimeoutError",
    "GatewayUnavailableError",
    "GatewayValidationError",
    "JuntosSeFazGatewayClient",
    "MAX_GATEWAY_PAYLOAD_BYTES",
    "MockJuntosSeFazGatewayClient",
    "PaymentGatewayClient",
    "get_payment_gateway_client",
    "validate_gateway_payment_id",
    "validate_payload_size",
]
