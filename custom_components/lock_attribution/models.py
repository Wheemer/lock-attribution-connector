"""Credential-free public operation evidence."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Binding:
    """An unambiguous registry association for a supported provider."""

    lock_id: str
    event_id: str
    registry_id: str
    device_id: str
    entry_id: str


@dataclass(frozen=True)
class Credential:
    """A public provider credential identified by its name entity, never a code."""

    registry_id: str
    entity_id: str
    unique_id: str
    kind: str
    name: str
    label: str = ""


@dataclass(frozen=True)
class Evidence:
    """Only metadata exported by a provider's confirmed operation event."""

    action: str
    record_id: int | None
    uid: int | None
    context_id: str | None
    user_id: str | None
    person: str | None
    method: str
    success: bool
    event_identity: str | None = None
    actor_user_id: str | None = None
    account_match: str | None = None
    occurred: str | None = None


@dataclass
class Operation:
    """An observed command and/or exact device record; no service payloads."""

    lock_id: str
    action: str
    context_id: str | None
    user_id: str | None
    created: float
    evidence: Evidence | None = None
    sequence: int = 0
    ha_name: str | None = None
    source: str | None = None
    valid: bool = True

    @property
    def person(self) -> str | None:
        """A controller source never makes the bridge account into a person."""
        if self.source is None and self.ha_name and self.context_id:
            return self.ha_name
        if self.evidence and self.evidence.person:
            return self.evidence.person
        return self.ha_name if self.source is None else None

    @property
    def method(self) -> str:
        """Return the accepted controller source or provider's operation method."""
        return self.source or (self.evidence.method if self.evidence else "Unknown")

    @property
    def display(self) -> str | None:
        """Keep presentation separate from identity and operation context."""
        if not self.valid or not self.evidence or not self.evidence.success:
            return None
        return f"{self.person} (via {self.method})" if self.person else self.method

    @property
    def account_user_id(self) -> str | None:
        """Use an explicit credential account or the verified HA caller."""
        if not self.valid or not self.evidence or not self.evidence.success:
            return None
        if self.source is None and self.ha_name and self.context_id:
            return self.user_id
        if self.evidence.context_id is None:
            return self.evidence.actor_user_id
        return None

    def attributes(self) -> dict[str, str | int | None]:
        """Automation metadata intentionally excludes credentials and PINs."""
        return {
            "lock_entity_id": self.lock_id,
            "action": self.action,
            "person": self.person,
            "account_user_id": self.account_user_id,
            "account_match": (
                "home_assistant"
                if self.account_user_id == self.user_id and self.account_user_id
                else self.evidence.account_match
                if self.evidence
                else None
            ),
            "source": self.method,
            "command_context_id": self.context_id,
            "command_user_id": self.user_id,
            "record_id": self.evidence.record_id if self.evidence else None,
            "uid": self.evidence.uid if self.evidence else None,
            "event_identity": self.evidence.event_identity if self.evidence else None,
        }
