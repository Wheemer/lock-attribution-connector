"""A new Last unlocked by sensor; existing provider entities stay untouched."""

from __future__ import annotations

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Context, HomeAssistant, State, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN
from .manager import Manager
from .models import Binding


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry[Manager],
    async_add_entities: AddEntitiesCallback,
) -> None:
    manager = entry.runtime_data
    added: set[str] = set()

    @callback
    def discover() -> None:
        sensors = []
        for binding in manager.bindings.values():
            if binding.registry_id not in added:
                added.add(binding.registry_id)
                sensors.append(LastUnlockedBySensor(manager, binding))
        if sensors:
            async_add_entities(sensors)

    entry.async_on_unload(manager.subscribe(discover))
    discover()


class LastUnlockedBySensor(SensorEntity, RestoreEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "last_unlocked_by"
    _attr_icon = "mdi:account-key"

    def __init__(self, manager: Manager, binding: Binding) -> None:
        self.manager = manager
        self.binding = binding
        self._restored: State | None = None
        self._attr_unique_id = f"lock_attribution_{binding.registry_id}"
        self._account_context_key: (
            tuple[int, str | None, str | None, str | None, bool] | None
        ) = None

    @property
    def device_info(self) -> dr.DeviceInfo | None:
        entry = self.manager.name_accounts.entry
        return dr.DeviceInfo(identifiers={(DOMAIN, entry.entry_id)}) if entry else None

    @property
    def current_binding(self) -> Binding | None:
        return next(
            (
                b
                for b in self.manager.bindings.values()
                if b.registry_id == self.binding.registry_id
            ),
            None,
        )

    @property
    def available(self) -> bool:
        return self.current_binding is not None

    @property
    def native_value(self) -> str | None:
        if not (binding := self.current_binding):
            return None
        record = self.manager.journal.latest.get(binding.lock_id)
        return (
            record.display
            if record
            else self._restored.state
            if self._restored
            else None
        )

    @property
    def extra_state_attributes(self) -> dict[str, str | int | None]:
        if not (binding := self.current_binding):
            return {}
        record = self.manager.journal.latest.get(binding.lock_id)
        if record:
            return record.attributes()
        if self._restored:
            keys = {
                "lock_entity_id",
                "action",
                "person",
                "account_user_id",
                "account_match",
                "source",
                "command_context_id",
                "command_user_id",
                "record_id",
                "uid",
                "event_identity",
            }
            return {
                **{k: v for k, v in self._restored.attributes.items() if k in keys},
                "last_unlock_at": self._restored.attributes.get(
                    "last_unlock_at", self._restored.last_updated.isoformat()
                ),
            }
        return {}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.manager.subscribe(self._refresh))
        previous = await self.async_get_last_state()
        if not self._valid_snapshot(previous):
            previous = None
            if "recorder" in self.hass.data:
                from functools import partial

                from homeassistant.components.recorder import get_instance
                from homeassistant.components.recorder.history import (
                    get_last_state_changes,
                )

                states = await get_instance(self.hass).async_add_executor_job(
                    partial(get_last_state_changes, self.hass, 100, self.entity_id)
                )
                previous = next(
                    (
                        state
                        for state in sorted(
                            states.get(self.entity_id, []),
                            key=lambda s: s.last_updated,
                            reverse=True,
                        )
                        if self._valid_snapshot(state)
                    ),
                    None,
                )
        if previous and self._valid_snapshot(previous):
            self._restored = previous
            uid = previous.attributes.get("account_user_id")
            if previous.attributes.get("source") == "Home Assistant":
                uid = previous.attributes.get("command_user_id")
            user = (
                await self.hass.auth.async_get_user(uid)
                if isinstance(uid, str)
                else None
            )
            if user and user.is_active and not user.system_generated:
                self.async_set_context(Context(user_id=user.id))
        self._update_account_context()

    def _valid_snapshot(self, state: State | None) -> bool:
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return False
        attrs = state.attributes
        person, source = attrs.get("person"), attrs.get("source")
        expected = f"{person} (via {source})" if person else source
        return bool(
            attrs.get("lock_entity_id") == self.binding.lock_id
            and attrs.get("action") == "lock.unlock"
            and isinstance(source, str)
            and source
            and state.state == expected
        )

    @callback
    def _refresh(self) -> None:
        self._update_account_context()
        self.async_write_ha_state()

    @callback
    def _update_account_context(self) -> None:
        binding = self.current_binding
        record = self.manager.journal.latest.get(binding.lock_id) if binding else None
        key = (
            (
                record.sequence,
                record.account_user_id,
                record.context_id,
                record.source,
                record.valid,
            )
            if record
            else None
        )
        if record:
            self._restored = None
        if key != self._account_context_key:
            self.async_set_context(
                Context(
                    user_id=record.account_user_id if record else None,
                    parent_id=record.context_id if record else None,
                )
            )
            self._account_context_key = key
