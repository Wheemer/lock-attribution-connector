"""Automatic registry discovery and exact public-event observation."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any

from homeassistant.auth import EVENT_USER_ADDED, EVENT_USER_REMOVED, EVENT_USER_UPDATED
from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntry
from homeassistant.const import (
    EVENT_CALL_SERVICE,
    EVENT_STATE_CHANGED,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import Context, Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .const import ACTIONS, EVENT_OPERATION, EVENT_UPDATED
from .journal import Journal, ReportResult
from .matterhub import MatterHub, MatterHubError, default_matterhub
from .models import Binding, Credential, Evidence
from .name_accounts import NameAccounts, clean_credential_name, clean_name
from .provider import Provider
from .ttlock import TTLockProvider


class Manager:
    """Observe public evidence; account suggestions never replace actual HA callers."""

    def __init__(
        self,
        hass: HomeAssistant,
        providers: tuple[Provider, ...] | None = None,
        *,
        entry: ConfigEntry[Any] | None = None,
        matterhub: MatterHub | None = None,
    ) -> None:
        self.hass = hass
        self.providers = {
            provider.domain: provider
            for provider in (
                providers if providers is not None else (TTLockProvider(),)
            )
        }
        self.journal = Journal()
        self.name_accounts = NameAccounts(hass, entry)
        self.matterhub = matterhub if matterhub is not None else default_matterhub(hass)
        self.bindings: dict[str, Binding] = {}
        self.listeners: set[Callable[[], None]] = set()
        self.unsubs: list[Callable[[], None]] = []
        self.entry_unsubs: dict[str, Callable[[], None]] = {}
        self.tasks: set[asyncio.Task[None]] = set()
        self.sequence = 0
        self.epoch = 0
        self.binding_epochs: dict[str, int] = {}
        self.running = False

    @callback
    def start(self) -> None:
        self.running = True
        self.unsubs.extend(
            [
                self.hass.bus.async_listen(EVENT_CALL_SERVICE, self._service),
                self.hass.bus.async_listen(EVENT_STATE_CHANGED, self._state),
                self.hass.bus.async_listen(EVENT_USER_ADDED, self._account_changed),
                self.hass.bus.async_listen(EVENT_USER_REMOVED, self._account_changed),
                self.hass.bus.async_listen(EVENT_USER_UPDATED, self._account_changed),
                self.hass.bus.async_listen(
                    er.EVENT_ENTITY_REGISTRY_UPDATED, self._registry
                ),
                async_dispatcher_connect(
                    self.hass, SIGNAL_CONFIG_ENTRY_CHANGED, self._entry_changed
                ),
                async_track_time_interval(
                    self.hass, self._expire, timedelta(seconds=30)
                ),
            ]
        )
        self.reconcile()

    async def stop(self) -> None:
        self.running = False
        for unsub in self.unsubs + list(self.entry_unsubs.values()):
            unsub()
        self.unsubs.clear()
        self.entry_unsubs.clear()
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks.clear()
        self.bindings.clear()
        self.binding_epochs.clear()
        self.journal = Journal()
        self.notify()

    @callback
    def _account_changed(self, _event: Event[Any]) -> None:
        self.notify()

    @callback
    def _expire(self, _now: Any) -> None:
        self.journal.expire()

    @callback
    def _registry(self, _event: Event[Any]) -> None:
        self.reconcile()

    @callback
    def _entry_changed(self, *_args: Any) -> None:
        self.reconcile()

    @callback
    def reconcile(self) -> None:
        if not self.running:
            return
        entries = [
            entry
            for entry in self.hass.config_entries.async_entries()
            if entry.domain in self.providers
        ]
        for entry_id in set(self.entry_unsubs) - {entry.entry_id for entry in entries}:
            self.entry_unsubs.pop(entry_id)()
        for config_entry in entries:
            if config_entry.entry_id not in self.entry_unsubs:
                self.entry_unsubs[config_entry.entry_id] = (
                    config_entry.async_on_state_change(self.reconcile)
                )
        candidates: dict[str, list[Binding]] = {}
        for provider in self.providers.values():
            for binding in provider.discover(self.hass):
                candidates.setdefault(binding.lock_id, []).append(binding)
        bindings = {
            lock_id: values[0]
            for lock_id, values in candidates.items()
            if len(values) == 1
        }
        for lock_id, old in self.bindings.items():
            if bindings.get(lock_id) != old:
                self.journal.withdraw(lock_id)
                self.name_accounts.seen.pop(old.registry_id, None)
                self.binding_epochs.pop(lock_id, None)
        for lock_id in bindings:
            if lock_id not in self.binding_epochs:
                self.epoch += 1
                self.binding_epochs[lock_id] = self.epoch
        changed = bindings != self.bindings
        self.bindings = bindings
        if changed:
            self.notify()

    def names_for(self, binding: Binding) -> set[str]:
        config = self.hass.config_entries.async_get_entry(binding.entry_id)
        provider = self.providers.get(config.domain) if config else None
        names = provider.credential_names(self.hass, binding) if provider else set()
        names.update(self.name_accounts.seen.get(binding.registry_id, {}))
        names.update(self.name_accounts.mapping(binding.registry_id))
        return {name for value in names if (name := clean_name(value))}

    def credentials_for(self, binding: Binding) -> list[Credential]:
        config = self.hass.config_entries.async_get_entry(binding.entry_id)
        provider = self.providers.get(config.domain) if config else None
        credentials = getattr(provider, "credentials", None)
        if not callable(credentials):
            return []
        return list(credentials(self.hass, binding))

    def credential(self, binding: Binding, registry_id: str) -> Credential | None:
        return next(
            (
                item
                for item in self.credentials_for(binding)
                if item.registry_id == registry_id
            ),
            None,
        )

    def _verified_name_entity(self, binding: Binding, credential: Credential) -> str:
        entry = er.async_get(self.hass).async_get(credential.entity_id)
        if (
            entry is None
            or entry.id != credential.registry_id
            or entry.domain != "text"
            or entry.platform not in self.providers
            or entry.config_entry_id != binding.entry_id
            or entry.device_id != binding.device_id
            or entry.disabled
        ):
            raise ValueError("The credential name entity is no longer available")
        return entry.entity_id

    async def rename_credential(
        self, binding: Binding, credential: Credential, value: str
    ) -> None:
        """Write a name to the exact BLE entity; never touch codes or cards."""
        name = clean_credential_name(value, allow_empty=True)
        if name is None:
            raise ValueError(
                "Credential names must be printable text up to 64 characters"
            )
        current = self.credential(binding, credential.registry_id)
        if current is None:
            raise ValueError("The credential is no longer available")
        entity_id = self._verified_name_entity(binding, current)
        await self.hass.services.async_call(
            "text",
            "set_value",
            {"entity_id": entity_id, "value": name},
            blocking=True,
        )
        state = self.hass.states.get(entity_id)
        written = (
            state.state.strip() if state and isinstance(state.state, str) else None
        )
        if written != name:
            raise ValueError("TTLock BLE did not keep the new credential name")
        if current.name and current.name != name:
            self.name_accounts.rename(binding.registry_id, current.name, name)
        slot = self.name_accounts.linked_slot(binding.registry_id, current.registry_id)
        if slot is not None:
            await self._sync_matter_name(binding, slot, name)
        self.notify()

    async def link_matter_slot(
        self, binding: Binding, credential: Credential, slot: int | None
    ) -> None:
        """Store an explicit slot choice. Matching names never create a link."""
        current = self.credential(binding, credential.registry_id)
        if current is None:
            raise ValueError("The credential is no longer available")
        if slot is None:
            self.name_accounts.set_slot(binding.registry_id, current.registry_id, None)
            self.notify()
            return
        slots = await self.matterhub.slots_for(binding.lock_id)
        if slots is None or not any(item.slot == slot for item in slots):
            raise MatterHubError("That Matter Hub slot is not available")
        self.name_accounts.set_slot(binding.registry_id, current.registry_id, slot)
        if current.name:
            await self._sync_matter_name(binding, slot, current.name)
        self.notify()

    async def _sync_matter_name(self, binding: Binding, slot: int, name: str) -> None:
        slots = await self.matterhub.slots_for(binding.lock_id)
        current = next((item for item in slots or [] if item.slot == slot), None)
        if current is None:
            raise MatterHubError("The linked Matter Hub slot is no longer available")
        if current.name == name:
            return
        await self.matterhub.rename(binding.lock_id, slot, name, current.updated_at)

    @callback
    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        self.listeners.add(listener)
        return lambda: self.listeners.discard(listener)

    @callback
    def notify(self) -> None:
        for listener in tuple(self.listeners):
            listener()

    @callback
    def _service(self, event: Event[Any]) -> None:
        data = event.data
        action = f"{data.get('domain')}.{data.get('service')}"
        if action not in ACTIONS:
            return
        # Read only target metadata, never the code field or the full payload.
        targets = data.get("service_data", {}).get("entity_id")
        if isinstance(targets, list) and len(targets) == 1:
            targets = targets[0]
        if isinstance(targets, str) and targets in self.bindings:
            self.journal.observe(
                targets, action, event.context.id, event.context.user_id
            )

    @callback
    def _state(self, event: Event[Any]) -> None:
        entity_id = event.data.get("entity_id", "")
        if isinstance(entity_id, str) and entity_id.startswith("text."):
            entry = er.async_get(self.hass).async_get(entity_id)
            if entry and entry.platform in self.providers:
                self.notify()
            return
        if not isinstance(entity_id, str) or not entity_id.startswith(
            ("lock.", "event.")
        ):
            return
        old, new = event.data.get("old_state"), event.data.get("new_state")
        previous_binding = next(
            (b for b in self.bindings.values() if b.event_id == entity_id), None
        )
        if (
            old is None
            or new is None
            or old.state in {STATE_UNAVAILABLE, STATE_UNKNOWN}
            or new.state in {STATE_UNAVAILABLE, STATE_UNKNOWN}
        ):
            self.reconcile()
        if (
            not previous_binding
            or self.bindings.get(previous_binding.lock_id) != previous_binding
        ):
            return
        if (
            new is None
            or old is None
            or new.state == old.state
            or new.state in {STATE_UNKNOWN, STATE_UNAVAILABLE}
            or new.attributes.get("restored")
        ):
            return
        config = self.hass.config_entries.async_get_entry(previous_binding.entry_id)
        provider = self.providers.get(config.domain) if config else None
        evidence = (
            provider.decode(new.attributes, context_user_id=new.context.user_id)
            if provider
            else None
        )
        if evidence is None:
            return
        if dt_util.parse_datetime(new.state):
            evidence = replace(evidence, occurred=new.state)
        if evidence.record_id is None:
            # Identity of this exact published EventEntity occurrence. This is
            # not the lock's clock, a synthetic acknowledgement, or a time match.
            evidence = replace(
                evidence,
                event_identity=f"{entity_id}:{new.state}",
                context_id=None,
                user_id=None,
            )
        self.sequence += 1
        task = self.hass.async_create_task(
            self._confirm(
                previous_binding,
                evidence,
                self.sequence,
                self.binding_epochs[previous_binding.lock_id],
            )
        )
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _confirm(
        self, binding: Binding, evidence: Evidence, sequence: int, epoch: int
    ) -> None:
        name = None
        if evidence.success and evidence.person and evidence.context_id is None:
            self.name_accounts.remember(binding.registry_id, evidence.person)
            users = await self.name_accounts.users()
            account_id, match = self.name_accounts.resolve(
                binding.registry_id, evidence.person, users
            )
            evidence = replace(evidence, actor_user_id=account_id, account_match=match)
        else:
            evidence = replace(evidence, actor_user_id=None, account_match=None)
        if evidence.actor_user_id:
            actor = await self.hass.auth.async_get_user(evidence.actor_user_id)
            if actor is None or not actor.is_active or actor.system_generated:
                evidence = replace(evidence, actor_user_id=None, account_match=None)
        if evidence.context_id and evidence.user_id:
            user = await self.hass.auth.async_get_user(evidence.user_id)
            if user and user.is_active and not user.system_generated:
                name = user.name
        if (
            not self.running
            or self.bindings.get(binding.lock_id) != binding
            or self.binding_epochs.get(binding.lock_id) != epoch
        ):
            return
        operation, fresh = self.journal.confirm(
            binding.lock_id, evidence, sequence, name
        )
        if fresh and operation.valid and evidence.success:
            self.hass.bus.async_fire(
                EVENT_OPERATION,
                operation.attributes(),
                context=Context(parent_id=operation.context_id),
            )
        self.notify()

    @callback
    def report(
        self, lock_id: str, action: str, context: str, user_id: str, source: str
    ) -> ReportResult:
        if lock_id not in self.bindings:
            return {"accepted": False}
        result, changed = self.journal.report(lock_id, action, context, user_id, source)
        if changed:
            self.hass.bus.async_fire(
                EVENT_UPDATED,
                changed.attributes(),
                context=Context(parent_id=changed.context_id),
            )
            self.notify()
        return result
