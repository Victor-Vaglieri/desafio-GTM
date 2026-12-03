from __future__ import annotations

import pytest

ALL_STATUSES: tuple[str, ...] = (
    "pending",
    "approved",
    "declined",
    "failed",
    "cancelled",
    "refunded",
)

TERMINAL_STATUSES: tuple[str, ...] = (
    "declined",
    "failed",
    "cancelled",
    "refunded",
)

ALLOWED_TRANSITIONS_MAP: dict[str, frozenset[str]] = {
    "pending": frozenset({"approved", "declined", "failed", "cancelled"}),
    "approved": frozenset({"refunded"}),
    "declined": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
    "refunded": frozenset(),
}

VALID_TRANSITIONS: list[tuple[str, str]] = [
    (current, target) for current, targets in ALLOWED_TRANSITIONS_MAP.items() for target in sorted(targets)
]

INVALID_TRANSITIONS: list[tuple[str, str]] = [
    (current, target)
    for current in ALL_STATUSES
    for target in ALL_STATUSES
    if target not in ALLOWED_TRANSITIONS_MAP[current]
]

ACTION_TARGET_MAP: dict[str, str] = {
    "approve": "approved",
    "decline": "declined",
    "cancel": "cancelled",
    "refund": "refunded",
}

VALID_ACTION_TRANSITIONS: list[tuple[str, str, str]] = [
    ("pending", "approve", "approved"),
    ("pending", "decline", "declined"),
    ("pending", "cancel", "cancelled"),
    ("approved", "refund", "refunded"),
]

INVALID_ACTION_TRANSITIONS: list[tuple[str, str, str]] = [
    (current, action, target)
    for current in ALL_STATUSES
    for action, target in ACTION_TARGET_MAP.items()
    if target not in ALLOWED_TRANSITIONS_MAP[current]
]


# ---------------------------------------------------------------------------
# Exhaustive Transition Matrix: can_transition & validate_transition
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("current_status", "target_status"), VALID_TRANSITIONS)
def test_valid_state_transitions_are_allowed(current_status: str, target_status: str) -> None:
    from app.services.state_machine import can_transition, validate_transition

    assert can_transition(current_status, target_status) is True
    # Must not raise for any valid transition.
    validate_transition(current_status, target_status)


@pytest.mark.parametrize(("current_status", "target_status"), INVALID_TRANSITIONS)
def test_invalid_state_transitions_are_rejected_with_metadata(
    current_status: str,
    target_status: str,
) -> None:
    from app.services.state_machine import (
        InvalidStateTransitionError,
        can_transition,
        validate_transition,
    )

    assert can_transition(current_status, target_status) is False

    with pytest.raises(InvalidStateTransitionError) as exc_info:
        validate_transition(current_status, target_status)

    exc = exc_info.value
    assert exc.current_status == current_status
    assert exc.target_status == target_status
    assert set(exc.allowed_targets) == ALLOWED_TRANSITIONS_MAP[current_status]
    assert current_status in str(exc)
    assert target_status in str(exc)


@pytest.mark.parametrize("status", ALL_STATUSES)
def test_self_transitions_are_strictly_forbidden(status: str) -> None:
    from app.services.state_machine import (
        InvalidStateTransitionError,
        can_transition,
        validate_transition,
    )

    assert can_transition(status, status) is False
    with pytest.raises(InvalidStateTransitionError) as exc_info:
        validate_transition(status, status)

    assert exc_info.value.current_status == status
    assert exc_info.value.target_status == status


@pytest.mark.parametrize("terminal_status", TERMINAL_STATUSES)
@pytest.mark.parametrize("target_status", ALL_STATUSES)
def test_terminal_states_forbid_all_outgoing_transitions(
    terminal_status: str,
    target_status: str,
) -> None:
    from app.services.state_machine import (
        InvalidStateTransitionError,
        can_transition,
        validate_transition,
    )

    assert can_transition(terminal_status, target_status) is False
    with pytest.raises(InvalidStateTransitionError) as exc_info:
        validate_transition(terminal_status, target_status)

    assert exc_info.value.current_status == terminal_status
    assert exc_info.value.target_status == target_status
    assert len(exc_info.value.allowed_targets) == 0


@pytest.mark.parametrize(
    ("current_status", "target_status"),
    [
        ("pending", "canceled"),  # single 'l' spelling must not be accepted
        ("pending", "unknown"),
        ("unknown", "approved"),
        ("", "approved"),
        ("pending", ""),
    ],
)
def test_unknown_or_misspelled_statuses_are_rejected(current_status: str, target_status: str) -> None:
    from app.services.state_machine import (
        InvalidStateTransitionError,
        can_transition,
        validate_transition,
    )

    assert can_transition(current_status, target_status) is False
    with pytest.raises((InvalidStateTransitionError, ValueError)):
        validate_transition(current_status, target_status)


# ---------------------------------------------------------------------------
# Action Resolution: resolve_action_transition
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("current_status", "action", "expected_target"), VALID_ACTION_TRANSITIONS)
def test_resolve_action_transition_returns_target_status_for_valid_actions(
    current_status: str,
    action: str,
    expected_target: str,
) -> None:
    from app.services.state_machine import resolve_action_transition

    result = resolve_action_transition(current_status, action)
    assert result == expected_target


@pytest.mark.parametrize(("current_status", "action", "expected_target"), INVALID_ACTION_TRANSITIONS)
def test_resolve_action_transition_rejects_disallowed_state_for_action(
    current_status: str,
    action: str,
    expected_target: str,
) -> None:
    from app.services.state_machine import InvalidStateTransitionError, resolve_action_transition

    with pytest.raises(InvalidStateTransitionError) as exc_info:
        resolve_action_transition(current_status, action)

    exc = exc_info.value
    assert exc.current_status == current_status
    assert exc.target_status == expected_target
    assert set(exc.allowed_targets) == ALLOWED_TRANSITIONS_MAP[current_status]


@pytest.mark.parametrize("unknown_action", ["chargeback", "capture", "void", "fail", "unknown", ""])
def test_resolve_action_transition_rejects_unknown_action(unknown_action: str) -> None:
    from app.services.state_machine import InvalidStateTransitionError, resolve_action_transition

    with pytest.raises((ValueError, InvalidStateTransitionError)):
        resolve_action_transition("pending", unknown_action)


# ---------------------------------------------------------------------------
# Canonical PaymentStatus Alignment Between Models and State Machine
# ---------------------------------------------------------------------------


def test_payment_status_str_enum_is_canonical_between_models_and_state_machine() -> None:
    from enum import StrEnum

    from app.db.models import Payment
    from app.db.models import PaymentStatus as ModelPaymentStatus
    from app.services import state_machine

    assert issubclass(ModelPaymentStatus, StrEnum)
    assert len(ModelPaymentStatus) == 6
    assert {member.value for member in ModelPaymentStatus} == set(ALL_STATUSES)
    assert state_machine.PaymentStatus is ModelPaymentStatus

    # Verify StrEnum instances interoperate directly with the state machine and Payment model default.
    assert state_machine.can_transition(ModelPaymentStatus("pending"), ModelPaymentStatus("approved")) is True
    assert state_machine.can_transition(ModelPaymentStatus("approved"), ModelPaymentStatus("refunded")) is True
    assert state_machine.can_transition(ModelPaymentStatus("cancelled"), ModelPaymentStatus("approved")) is False

    status_column = Payment.__table__.c.status
    assert status_column.default is not None
    assert status_column.default.arg == ModelPaymentStatus("pending")
