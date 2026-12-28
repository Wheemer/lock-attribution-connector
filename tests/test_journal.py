"""Exact evidence, replay and bounded metadata regressions."""

from __future__ import annotations

from dataclasses import replace

import pytest

from custom_components.lock_attribution.journal import Journal, valid_source
from custom_components.lock_attribution.models import Evidence

LOCK = "lock.any_vendor"
ACTION = "lock.unlock"


def evidence(**kwargs):
    return replace(
        Evidence(ACTION, 7, 42, "ctx", "caller", None, "Home Assistant", True), **kwargs
    )


@pytest.mark.parametrize("source", ["Google", "Orbit Home", "Example Controller 17"])
def test_pending_to_confirmed_arbitrary_source(source):
    journal = Journal()
    assert journal.report(LOCK, ACTION, "ctx", "caller", source)[0] == {
        "accepted": False
    }
    journal.observe(LOCK, ACTION, "ctx", "caller")
    assert journal.report(LOCK, ACTION, "ctx", "caller", source)[0] == {
        "accepted": True
    }
    operation, fresh = journal.confirm(LOCK, evidence(), 1, "Bridge user")
    assert fresh
    assert journal.report(LOCK, ACTION, "ctx", "caller", source)[0] == {
        "accepted": True
    }
    assert operation.display == source  # Bridge account is not a Google person.
    assert operation.attributes()["command_user_id"] == "caller"


@pytest.mark.parametrize(
    ("lock", "action", "context", "caller"),
    [
        ("lock.other", ACTION, "ctx", "caller"),
        (LOCK, "lock.lock", "ctx", "caller"),
        (LOCK, ACTION, "different", "caller"),
        (LOCK, ACTION, "ctx", "other"),
    ],
)
def test_report_must_match_every_command_field(lock, action, context, caller):
    journal = Journal()
    journal.observe(LOCK, ACTION, "ctx", "caller")
    journal.confirm(LOCK, evidence(), 1)
    assert journal.report(lock, action, context, caller, "Controller")[0] == {
        "accepted": False
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"context_id": "other"},
        {"user_id": "other"},
        {"action": "lock.lock"},
        {"context_id": None, "user_id": None},
    ],
)
def test_unrelated_evidence_never_confirms_command(changes):
    journal = Journal()
    journal.observe(LOCK, ACTION, "ctx", "caller")
    journal.confirm(LOCK, evidence(**changes), 1)
    assert journal.report(LOCK, ACTION, "ctx", "caller", "Google")[0] == {
        "accepted": True
    }
    assert LOCK not in journal.latest or journal.latest[LOCK].display != "Google"


def test_idempotent_report_and_conflicting_source():
    journal = Journal()
    journal.observe(LOCK, ACTION, "ctx", "caller")
    journal.confirm(LOCK, evidence(), 1)
    first, changed = journal.report(LOCK, ACTION, "ctx", "caller", "Google")
    assert first == {"accepted": True} and changed is not None
    second, changed = journal.report(LOCK, ACTION, "ctx", "caller", "Google")
    assert second == first and changed is None
    assert journal.report(LOCK, ACTION, "ctx", "caller", "Alexa")[0] == {
        "accepted": False
    }


def test_failed_evidence_rejected():
    journal = Journal()
    journal.observe(LOCK, ACTION, "ctx", "caller")
    journal.confirm(LOCK, evidence(success=False), 1)
    assert journal.report(LOCK, ACTION, "ctx", "caller", "Google")[0] == {
        "accepted": False
    }
    assert LOCK not in journal.latest


@pytest.mark.parametrize(
    "change", [{"record_id": 8}, {"context_id": "other"}, {"user_id": "other"}]
)
def test_ambiguous_record_or_command_cannot_be_attributed(change):
    journal = Journal()
    journal.observe(LOCK, ACTION, "ctx", "caller")
    journal.confirm(LOCK, evidence(), 1)
    journal.confirm(LOCK, evidence(**change), 2)
    assert journal.report(LOCK, ACTION, "ctx", "caller", "Google")[0] == {
        "accepted": False
    }


def test_duplicated_context_is_not_unique():
    journal = Journal()
    journal.observe(LOCK, ACTION, "ctx", "caller")
    journal.observe(LOCK, ACTION, "ctx", "caller")
    journal.confirm(LOCK, evidence(), 1)
    assert journal.report(LOCK, ACTION, "ctx", "caller", "Google")[0] == {
        "accepted": False
    }


def test_identical_record_not_another_operation():
    journal = Journal()
    first, fresh = journal.confirm(
        LOCK,
        evidence(context_id=None, user_id=None, person="Alice", method="Keypad"),
        1,
    )
    second, fresh2 = journal.confirm(
        LOCK,
        evidence(context_id=None, user_id=None, person="Alice", method="Keypad"),
        2,
    )
    assert first is second and fresh and not fresh2
    assert first.display == "Alice (via Keypad)"


def test_late_report_does_not_replace_more_recent_unlock():
    journal = Journal()
    journal.observe(LOCK, ACTION, "ctx", "caller")
    old, _ = journal.confirm(LOCK, evidence(), 1)
    new, _ = journal.confirm(
        LOCK,
        evidence(
            record_id=8,
            context_id=None,
            user_id=None,
            person="New person",
            method="Keypad",
        ),
        2,
    )
    assert journal.report(LOCK, ACTION, "ctx", "caller", "Google")[0] == {
        "accepted": True
    }
    assert journal.latest[LOCK] is new and old is not new


def test_receipt_sequence_wins_when_async_lookup_finishes_out_of_order():
    journal = Journal()
    new, _ = journal.confirm(LOCK, evidence(record_id=8, context_id=None), 2)
    journal.confirm(LOCK, evidence(record_id=7, context_id=None), 1)
    assert journal.latest[LOCK] is new


def test_lock_replaces_last_entry_when_it_is_newer():
    journal = Journal()
    unlocked, _ = journal.confirm(LOCK, evidence(), 1)
    locked, fresh = journal.confirm(
        LOCK, evidence(record_id=8, action="lock.lock", context_id=None), 2
    )
    assert fresh and journal.latest[LOCK] is locked
    assert journal.latest[LOCK] is not unlocked


def test_expiry_bounds_and_withdrawal():
    now = [0.0]
    journal = Journal(lambda: now[0])
    journal.observe(LOCK, ACTION, "ctx", "caller")
    now[0] = 120.0
    assert journal.report(LOCK, ACTION, "ctx", "caller", "Google")[0] == {
        "accepted": False
    }
    for index in range(600):
        journal.observe(LOCK, ACTION, str(index), "caller")
        journal.confirm(LOCK, evidence(context_id=str(index), record_id=index), index)
    assert len(journal.commands) <= 256 and len(journal.records) <= 512
    journal.withdraw(LOCK)
    assert not journal.commands and not journal.records and not journal.latest


@pytest.mark.parametrize("value", ["", "   ", "x" * 129, "a\x00b", "a\nb", "a\x7fb"])
def test_invalid_sources(value):
    assert valid_source(value) is None


def test_expired_record_metadata_is_erased_but_replay_tombstone_remains():
    now = [0.0]
    journal = Journal(lambda: now[0])
    journal.observe(LOCK, ACTION, "ctx", "caller")
    journal.confirm(LOCK, evidence(), 1, "Old account")
    journal.confirm(LOCK, evidence(record_id=8, context_id=None, user_id=None), 2)
    now[0] = 121.0
    journal.expire()
    assert journal.records[(LOCK, 42, 7)] is None
    replay, fresh = journal.confirm(LOCK, evidence(), 3)
    assert not fresh and not replay.valid
    assert journal.latest[LOCK].evidence.record_id == 8


def test_missing_hardware_evidence_expires_without_publishing_any_unlock():
    now = [0.0]
    journal = Journal(lambda: now[0])
    journal.observe(LOCK, ACTION, "failed-service", "caller")
    assert journal.report(LOCK, ACTION, "failed-service", "caller", "Google")[0] == {
        "accepted": True
    }
    assert not journal.latest
    now[0] = 121.0
    assert journal.report(LOCK, ACTION, "failed-service", "caller", "Google")[0] == {
        "accepted": False
    }
    assert not journal.latest


@pytest.mark.parametrize("action", ["light.turn_on", "lock.unrecognized", ""])
def test_unsupported_actions_never_enter_command_journal(action):
    journal = Journal()
    journal.observe(LOCK, action, "ctx", "caller")
    assert not journal.commands
    assert journal.report(LOCK, action, "ctx", "caller", "Google")[0] == {
        "accepted": False
    }


def test_exact_provider_event_identity_without_inventing_record_id():
    journal = Journal()
    physical = evidence(
        record_id=None,
        uid=None,
        context_id=None,
        user_id=None,
        person="Alice",
        method="Keypad",
        event_identity="event.lock:one",
    )
    first, fresh = journal.confirm(LOCK, physical, 1)
    assert fresh and first.display == "Alice (via Keypad)"
    assert first.attributes()["record_id"] is None
    assert first.attributes()["event_identity"] == "event.lock:one"
    assert journal.confirm(LOCK, physical, 2) == (first, False)
    second, fresh = journal.confirm(
        LOCK, replace(physical, person="Bob", event_identity="event.lock:two"), 3
    )
    assert fresh and second.display == "Bob (via Keypad)"
    assert journal.latest[LOCK] is second


@pytest.mark.parametrize(
    "changes",
    [
        {"event_identity": None},
        {"context_id": "ctx"},
        {"user_id": "caller"},
    ],
)
def test_missing_record_never_confirms_remote_command(changes):
    journal = Journal()
    journal.observe(LOCK, ACTION, "ctx", "caller")
    physical = evidence(
        record_id=None,
        uid=None,
        context_id=None,
        user_id=None,
        event_identity="event.lock:one",
    )
    physical = replace(physical, **changes)
    operation, fresh = journal.confirm(LOCK, physical, 1)
    assert not fresh and not operation.valid
    assert not journal.latest
    assert journal.report(LOCK, ACTION, "ctx", "caller", "Google")[0] == {
        "accepted": True
    }
    assert not journal.latest
