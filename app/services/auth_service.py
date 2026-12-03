from __future__ import annotations

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import hash_password, verify_password
from app.db.models import User

logger = logging.getLogger(__name__)

_DEMO_PASSWORD_PLACEHOLDER_MARKERS: tuple[str, ...] = (
    "change_me",
    "change-me",
    "changeme",
    "replace",
    "<replace",
    "placeholder",
    "example",
    "your-",
    "your_",
)


class EmailAlreadyRegisteredError(Exception):
    """Raised when attempting to register an email that already exists."""


class InvalidCredentialsError(Exception):
    """Raised when login credentials do not match an active user."""


def normalize_email(email: str) -> str:
    """Normalize an email address to lowercase without surrounding whitespace."""
    return email.strip().lower()


def get_user_by_id(session: Session, user_id: uuid.UUID) -> User | None:
    """Fetch a user by primary key UUID."""
    return session.get(User, user_id)


def get_user_by_email(session: Session, email: str) -> User | None:
    """Fetch a user by normalized email address."""
    normalized = normalize_email(email)
    return session.scalar(select(User).where(User.email == normalized))


def _is_placeholder_demo_password(password: str) -> bool:
    stripped = password.strip()
    if not stripped:
        return True
    lowered = stripped.lower()
    return any(marker in lowered for marker in _DEMO_PASSWORD_PLACEHOLDER_MARKERS)


def seed_demo_user(session: Session, settings: Settings) -> User | None:
    """Ensure the configured demo user exists in a strictly idempotent manner."""
    if not settings.seed_demo_user:
        logger.info("Skipping demo user seed because SEED_DEMO_USER is disabled")
        return None

    if _is_placeholder_demo_password(settings.demo_user_password):
        logger.warning("Skipping demo user seed because DEMO_USER_PASSWORD is empty or uses a placeholder")
        return None

    email = normalize_email(settings.demo_user_email)
    existing = get_user_by_email(session, email)
    if existing is not None:
        return existing

    demo_user = User(
        email=email,
        full_name="Demo User",
        password_hash=hash_password(settings.demo_user_password),
        is_active=True,
    )
    try:
        with session.begin_nested():
            session.add(demo_user)
            session.flush()
    except IntegrityError:
        existing_after_conflict = get_user_by_email(session, email)
        if existing_after_conflict is not None:
            return existing_after_conflict
        raise

    session.commit()
    session.refresh(demo_user)
    return demo_user


def register_user(
    session: Session,
    *,
    email: str,
    password: str,
    full_name: str,
) -> User:
    """Create a new user account, raising EmailAlreadyRegisteredError on duplicate email."""
    normalized = normalize_email(email)
    if get_user_by_email(session, normalized) is not None:
        raise EmailAlreadyRegisteredError("Email is already registered.")

    user = User(
        email=normalized,
        full_name=full_name.strip(),
        password_hash=hash_password(password),
        is_active=True,
    )
    session.add(user)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise EmailAlreadyRegisteredError("Email is already registered.") from exc

    session.refresh(user)
    return user


def authenticate_user(session: Session, *, email: str, password: str) -> User:
    """Authenticate a user by email and plaintext password."""
    user = get_user_by_email(session, email)
    if user is None or not user.is_active or not verify_password(password, user.password_hash):
        raise InvalidCredentialsError("Invalid email or password.")
    return user
