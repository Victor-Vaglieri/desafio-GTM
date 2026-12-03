from __future__ import annotations

from collections.abc import Iterable

from app.db.models import PaymentStatus

ALL_PAYMENT_STATUSES: frozenset[PaymentStatus] = frozenset(PaymentStatus)

TERMINAL_PAYMENT_STATUSES: frozenset[PaymentStatus] = frozenset(
    {
        PaymentStatus.DECLINED,
        PaymentStatus.FAILED,
        PaymentStatus.CANCELLED,
        PaymentStatus.REFUNDED,
    }
)

ALLOWED_TRANSITIONS: dict[PaymentStatus, frozenset[PaymentStatus]] = {
    PaymentStatus.PENDING: frozenset(
        {
            PaymentStatus.APPROVED,
            PaymentStatus.DECLINED,
            PaymentStatus.FAILED,
            PaymentStatus.CANCELLED,
        }
    ),
    PaymentStatus.APPROVED: frozenset({PaymentStatus.REFUNDED}),
    PaymentStatus.DECLINED: frozenset(),
    PaymentStatus.FAILED: frozenset(),
    PaymentStatus.CANCELLED: frozenset(),
    PaymentStatus.REFUNDED: frozenset(),
}

ACTION_TARGET_STATUS: dict[str, PaymentStatus] = {
    "approve": PaymentStatus.APPROVED,
    "decline": PaymentStatus.DECLINED,
    "cancel": PaymentStatus.CANCELLED,
    "refund": PaymentStatus.REFUNDED,
}


class InvalidStateTransitionError(Exception):
    """Raised when a payment lifecycle transition violates the allowed state matrix."""

    def __init__(
        self,
        current_status: str,
        target_status: str,
        allowed_targets: Iterable[str] = (),
    ) -> None:
        self.current_status: str = current_status
        self.target_status: str = target_status
        self.allowed_targets: frozenset[str] = frozenset(allowed_targets)

        allowed_summary = ", ".join(sorted(self.allowed_targets)) if self.allowed_targets else "none (terminal state)"
        message = (
            f"Invalid payment state transition from '{current_status}' to '{target_status}'. "
            f"Allowed targets: {allowed_summary}."
        )
        super().__init__(message)


def _lookup_allowed_targets(current_status: str) -> frozenset[PaymentStatus]:
    try:
        canonical_status = PaymentStatus(current_status)
    except ValueError:
        return frozenset()
    return ALLOWED_TRANSITIONS.get(canonical_status, frozenset())


def can_transition(current_status: str, target_status: str) -> bool:
    """Return True if transitioning from current_status to target_status is allowed."""
    allowed = _lookup_allowed_targets(current_status)
    return target_status in allowed


def validate_transition(current_status: str, target_status: str) -> None:
    """Validate a payment state transition, raising InvalidStateTransitionError if disallowed."""
    allowed = _lookup_allowed_targets(current_status)
    if target_status not in allowed:
        raise InvalidStateTransitionError(
            current_status=current_status,
            target_status=target_status,
            allowed_targets=allowed,
        )


def resolve_action_transition(current_status: str, action: str) -> PaymentStatus:
    """Resolve a lifecycle action name to its target status after validating the transition."""
    target_status = ACTION_TARGET_STATUS.get(action)
    if target_status is None:
        supported = ", ".join(sorted(ACTION_TARGET_STATUS))
        raise ValueError(f"Unknown payment lifecycle action: {action!r}. Supported actions: {supported}.")

    validate_transition(current_status, target_status)
    return target_status
