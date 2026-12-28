"""Malformed and incomplete provider data cannot become an actor."""

from __future__ import annotations

import pytest

from custom_components.lock_attribution.ttlock import decode


@pytest.mark.parametrize(
    "change",
    [
        {"record_id": None},
        {"record_id": True},
        {"record_id": -1},
        {"record_type": None},
        {"event_type": "other"},
        {"event_type": []},
        {"event_type": {}},
        {"record_type": "double_check_passcode_unlock"},
        {"event_type": "lock"},
    ],
)
def test_bad_operation(change):
    assert (
        decode(
            {
                "event_type": "unlock",
                "record_type": "mobile_unlock",
                "record_id": 1,
                **change,
            }
        )
        is None
    )


@pytest.mark.parametrize(
    "change",
    [
        {"uid": None},
        {"uid": 0},
        {"uid": True},
        {"command_context_id": ""},
        {"command_user_id": ""},
    ],
)
def test_no_exact_app_command_metadata_without_complete_evidence(change):
    event = decode(
        {
            "event_type": "unlock",
            "record_type": "mobile_unlock",
            "record_id": 1,
            "uid": 42,
            "command_context_id": "ctx",
            "command_user_id": "caller",
            **change,
        }
    )
    assert event.context_id is None and event.person is None
    assert event.method == "Bluetooth"


def test_credential_name_is_never_treated_as_an_app_actor():
    event = decode(
        {
            "event_type": "unlock",
            "record_type": "mobile_unlock",
            "record_id": 1,
            "credential_name": "Administrator",
        }
    )
    assert event.person is None


def test_failed_app_event_is_explicit_failure():
    event = decode(
        {
            "event_type": "unlock_failed",
            "record_type": "app_unlock_failed_lock_reverse",
            "record_id": 1,
            "uid": 42,
            "command_context_id": "ctx",
            "command_user_id": "caller",
        }
    )
    assert event.action == "lock.unlock" and not event.success


def test_confirmed_keypad_without_remote_acknowledgement_id():
    event = decode(
        {
            "event_type": "unlock",
            "record_type": "keyboard_password_unlock",
            "credential_type": "passcode",
            "credential_name": "Alice",
            "command_context_id": "unrelated",
            "command_user_id": "caller",
        }
    )
    assert event is not None and event.record_id is None
    assert event.person == "Alice" and event.method == "Keypad"
    assert event.context_id is None and event.user_id is None


@pytest.mark.parametrize(
    "changes",
    [
        {"record_id": True},
        {"record_id": -1},
        {"record_id": "7"},
        {"record_type": "unknown_unlock"},
        {"record_type": "double_check_passcode_unlock"},
        {"credential_type": "app"},
        {"event_type": "lock"},
    ],
)
def test_unidentified_or_inconsistent_keypad_event_is_rejected(changes):
    assert (
        decode(
            {
                "event_type": "unlock",
                "record_type": "keyboard_password_unlock",
                "credential_type": "passcode",
                **changes,
            }
        )
        is None
    )


def test_unnamed_confirmed_keypad_does_not_invent_person():
    event = decode(
        {
            "event_type": "unlock",
            "record_type": "keyboard_password_unlock",
            "credential_type": "passcode",
        }
    )
    assert event is not None and event.person is None and event.method == "Keypad"
