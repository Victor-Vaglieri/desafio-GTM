from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator

_EMAIL_PATTERN = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")


def _validate_email_address(value: str) -> str:
    normalized = value.strip().lower()
    if len(normalized) > 255 or not _EMAIL_PATTERN.match(normalized):
        raise ValueError("Invalid email address format.")
    return normalized


NormalizedEmail = Annotated[str, AfterValidator(_validate_email_address)]


class RegisterRequest(BaseModel):
    """Payload to register a new user account."""

    email: NormalizedEmail = Field(
        ...,
        description="Unique user email address.",
        examples=["alice@example.com"],
    )
    password: str = Field(
        ...,
        min_length=8,
        max_length=128,
        description="Account password (minimum 8 characters).",
        examples=["StrongPassword123!"],
    )
    full_name: str = Field(
        ...,
        min_length=1,
        max_length=255,
        description="User full display name.",
        examples=["Alice Silva"],
    )

    @field_validator("full_name")
    @classmethod
    def _strip_full_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("full_name must not be blank.")
        return stripped


class LoginRequest(BaseModel):
    """Payload to authenticate and obtain a Bearer JWT access token."""

    email: NormalizedEmail = Field(
        ...,
        description="Registered user email address.",
        examples=["demo@desagio.local"],
    )
    password: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Account password.",
        examples=["<configured-password>"],
    )


class UserResponse(BaseModel):
    """Public user profile representation (never exposes password hashes)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID = Field(..., examples=["550e8400-e29b-41d4-a716-446655440000"])
    email: str = Field(..., examples=["demo@desagio.local"])
    full_name: str = Field(..., examples=["Demo User"])
    is_active: bool = Field(..., examples=[True])
    created_at: datetime = Field(..., examples=["2026-12-03T12:00:00Z"])


class TokenResponse(BaseModel):
    """JWT Bearer token response returned on successful login."""

    access_token: str = Field(
        ...,
        description="Signed HS256 JWT access token.",
        examples=["eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."],
    )
    token_type: Literal["bearer"] = Field(default="bearer", examples=["bearer"])
    expires_in: int = Field(
        ...,
        description="Token lifetime in seconds.",
        examples=[3600],
    )
    user: UserResponse
