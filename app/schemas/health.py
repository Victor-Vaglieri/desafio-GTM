from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    """Service liveness and database readiness payload."""

    status: Literal["ok", "degraded"] = Field(..., examples=["ok"])
    database: Literal["ok", "error"] = Field(..., examples=["ok"])
    gateway_mode: str = Field(..., examples=["mock"])
