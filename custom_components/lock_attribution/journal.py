"""Exact association with bounded metadata and no timestamp inference."""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable
from typing import TypedDict

from .const import ACTIONS, MAX_OPERATIONS, MAX_RECORDS, RETENTION_SECONDS
from .models import Evidence, Operation


class ReportResult(TypedDict, total=False):
    accepted: bool
    pending: bool


def valid_source(value: str) -> str | None:
    value = value.strip()
    if (
        not value
        or len(value) > 128
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        return None
    return value


class Journal:
    """Device identity binds source to one independently observed service call."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.commands: OrderedDict[tuple[str, str, str], Operation] = OrderedDict()
        self.records: OrderedDict[
            tuple[str, int | None, int | str], Operation | None
        ] = OrderedDict()
        self.latest: dict[str, Operation] = {}

    def expire(self) -> None:
        now = self.clock()
        for key, command in list(self.commands.items()):
            if now - command.created >= RETENTION_SECONDS:
                del self.commands[key]
        while len(self.commands) > MAX_OPERATIONS:
            self.commands.popitem(last=False)
        for identity, record in self.records.items():
            if (
                record
                and now - record.created >= RETENTION_SECONDS
                and self.latest.get(identity[0]) is not record
            ):
                self.records[identity] = None
        while len(self.records) > MAX_RECORDS:
            self.records.popitem(last=False)

    def observe(
        self, lock_id: str, action: str, context: str, user_id: str | None
    ) -> None:
        if action not in ACTIONS or not context:
            return
        self.expire()
        key = (lock_id, action, context)
        if existing := self.commands.get(key):
            existing.valid = False
            return
        self.commands[key] = Operation(lock_id, action, context, user_id, self.clock())
        self.expire()

    def confirm(
        self,
        lock_id: str,
        evidence: Evidence,
        sequence: int,
        ha_name: str | None = None,
    ) -> tuple[Operation, bool]:
        self.expire()
        if evidence.record_id is None and (
            not evidence.event_identity
            or evidence.context_id is not None
            or evidence.user_id is not None
        ):
            return Operation(
                lock_id, evidence.action, None, None, self.clock(), valid=False
            ), False
        identity = (
            lock_id,
            evidence.uid,
            evidence.record_id
            if evidence.record_id is not None
            else f"event:{evidence.event_identity}",
        )
        key = (lock_id, evidence.action, evidence.context_id or "")
        command = self.commands.get(key) if evidence.context_id else None
        if identity in self.records:
            previous = self.records[identity]
            if previous is None:
                if command:
                    command.valid = False
                return Operation(
                    lock_id, evidence.action, None, None, self.clock(), valid=False
                ), False
            if previous.evidence != evidence:
                previous.valid = False
                if command:
                    command.valid = False
            return previous, False
        if command and command.user_id == evidence.user_id:
            operation = command
            if command.evidence is not None:
                command.valid = False
        else:
            # A foreign/missing context never borrows a nearby command's actor.
            operation = Operation(lock_id, evidence.action, None, None, self.clock())
            ha_name = None
        operation.evidence = evidence
        operation.sequence = sequence
        operation.ha_name = ha_name
        self.records[identity] = operation
        self.expire()
        if evidence.success and evidence.action in {
            "lock.lock",
            "lock.unlock",
            "lock.open",
        }:
            latest = self.latest.get(lock_id)
            if latest is None or sequence > latest.sequence:
                self.latest[lock_id] = operation
        return operation, True

    def report(
        self, lock_id: str, action: str, context: str, user_id: str, source: str
    ) -> tuple[ReportResult, Operation | None]:
        self.expire()
        source = valid_source(source) or ""
        operation = self.commands.get((lock_id, action, context))
        if (
            not source
            or not operation
            or not operation.valid
            or operation.user_id != user_id
        ):
            return {"accepted": False}, None
        if operation.evidence is not None and not operation.evidence.success:
            return {"accepted": False}, None
        if operation.source is not None:
            return {"accepted": operation.source == source}, None
        operation.source = source
        # Accept as soon as the exact command is known. Device confirmation
        # still decides whether the source is shown.
        return {"accepted": True}, operation if operation.evidence else None

    def withdraw(self, lock_id: str) -> None:
        self.commands = OrderedDict(
            (k, v) for k, v in self.commands.items() if k[0] != lock_id
        )
        self.records = OrderedDict(
            (k, v) for k, v in self.records.items() if k[0] != lock_id
        )
        self.latest.pop(lock_id, None)
