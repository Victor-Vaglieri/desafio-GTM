from __future__ import annotations

from app.core.config import Settings, get_settings
from app.gateway.base import PaymentGatewayClient
from app.gateway.juntosefaz_client import JuntosSeFazGatewayClient
from app.gateway.mock_client import MockJuntosSeFazGatewayClient


def get_payment_gateway_client(settings: Settings | None = None) -> PaymentGatewayClient:
    """Instantiate the configured payment gateway adapter (mock or staging)."""
    resolved_settings = settings if settings is not None else get_settings()

    if resolved_settings.gateway_mode == "mock":
        return MockJuntosSeFazGatewayClient()

    if resolved_settings.gateway_mode == "staging":
        token = resolved_settings.juntos_se_faz_api_token.strip()
        if not token:
            raise ValueError("JUNTOS_SE_FAZ_API_TOKEN must be configured when GATEWAY_MODE is 'staging'.")
        return JuntosSeFazGatewayClient(
            base_url=resolved_settings.juntos_se_faz_base_url,
            api_token=token,
        )

    raise ValueError(f"Unsupported GATEWAY_MODE: {resolved_settings.gateway_mode!r}")
