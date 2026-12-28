"""Native account and Matter Hub slot selectors on the connector device."""

from __future__ import annotations

import hashlib
from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .manager import Manager
from .matterhub import MatterHubError
from .models import Binding, Credential

UNASSIGNED_LABEL = "Unassigned"
UNLINKED = "Unlinked"
MAX_ACCOUNT_LABEL_LENGTH = 160


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry[Manager],
    async_add_entities: AddEntitiesCallback,
) -> None:
    manager = entry.runtime_data
    added_accounts: set[tuple[str, str]] = set()

    @callback
    def discover() -> None:
        entities: list[NameAccountSelect] = []
        registry = er.async_get(hass)
        for binding in manager.bindings.values():
            kept_accounts: set[str] = set()
            for credential in manager.credentials_for(binding):
                name = credential.name.strip()
                if not name:
                    continue
                unique = f"name_account_{binding.registry_id}_{credential.registry_id}"
                kept_accounts.add(unique)
                identity = (binding.registry_id, credential.registry_id)
                if identity not in added_accounts:
                    added_accounts.add(identity)
                    entities.append(
                        NameAccountSelect(
                            manager,
                            entry,
                            binding,
                            name,
                            credential_id=credential.registry_id,
                        )
                    )
                    entities[-1]._slot_label = credential.label or name
                    entities[-1]._attr_translation_placeholders = {
                        "name": credential.label or name
                    }
            for item in list(registry.entities.values()):
                if item.config_entry_id != entry.entry_id or item.domain != "select":
                    continue
                unique = item.unique_id or ""
                if unique.startswith("matter_slot_") or (
                    unique.startswith(f"name_account_{binding.registry_id}_")
                    and unique not in kept_accounts
                ):
                    registry.async_remove(item.entity_id)
        if entities:
            async_add_entities(entities, update_before_add=True)

    entry.async_on_unload(manager.subscribe(discover))
    discover()


class ConnectorSelect(SelectEntity):
    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self, manager: Manager, entry: ConfigEntry[Manager], binding: Binding
    ) -> None:
        self.manager = manager
        self.entry = entry
        self.binding = binding
        self._lock_id = binding.lock_id

    @property
    def device_info(self) -> dr.DeviceInfo:
        return dr.DeviceInfo(
            identifiers={(DOMAIN, self.entry.entry_id)},
            name="Lock Attribution Connector",
            manufacturer="Lock Attribution Connector",
            model="Lock Attribution Connector",
        )

    @property
    def available(self) -> bool:
        lock = er.async_get(self.hass).async_get(self.binding.registry_id)
        return bool(
            lock
            and lock.domain == "lock"
            and lock.config_entry_id == self.binding.entry_id
            and lock.device_id == self.binding.device_id
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.manager.subscribe(self._refresh))

    @callback
    def _refresh(self) -> None:
        self.async_schedule_update_ha_state(force_refresh=True)

    def _lock_label(self) -> str:
        lock = er.async_get(self.hass).async_get(self.binding.registry_id)
        self._lock_id = lock.entity_id if lock else self.binding.lock_id
        state = self.hass.states.get(self._lock_id)
        return state.name if state else self._lock_id


class NameAccountSelect(ConnectorSelect):
    _attr_translation_key = "name_account"
    _attr_icon = "mdi:account-switch"

    def __init__(
        self,
        manager: Manager,
        entry: ConfigEntry[Manager],
        binding: Binding,
        name: str,
        credential_id: str | None = None,
    ):
        super().__init__(manager, entry, binding)
        self.credential_id = credential_id
        self.reported_name = name
        if credential_id:
            self._attr_unique_id = f"name_account_{binding.registry_id}_{credential_id}"
        else:
            digest = hashlib.sha256(name.encode()).hexdigest()
            self._attr_unique_id = f"name_account_{binding.registry_id}_{digest}"
        self._attr_options = []
        self._choices: dict[str, str | None] = {}
        self._account_id: str | None = None
        self._match: str | None = None
        self._slot_label = name
        self._attr_translation_placeholders = {"name": name}

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "lock_entity_id": self._lock_id,
            "reported_name": self.reported_name,
            "account_user_id": self._account_id,
            "account_match": self._match,
        }

    def _current_name(self) -> str:
        if self.credential_id:
            current = self.manager.credential(self.binding, self.credential_id)
            if current and current.name.strip():
                return current.name.strip()
        return self.reported_name

    async def async_update(self) -> None:
        self._lock_label()
        self.reported_name = self._current_name()
        if self.credential_id:
            current = self.manager.credential(self.binding, self.credential_id)
            if current and current.label:
                self._slot_label = current.label
        users = await self.manager.name_accounts.users()
        account, match = self.manager.name_accounts.resolve(
            self.binding.registry_id, self.reported_name, users
        )
        choices: dict[str, str | None] = {UNASSIGNED_LABEL: None}
        labels = [u.name or u.id for u in users.values()]
        for user in sorted(users.values(), key=lambda u: (u.name or u.id).casefold()):
            full_label = user.name or user.id
            label = full_label[:MAX_ACCOUNT_LABEL_LENGTH]
            if len(full_label) > MAX_ACCOUNT_LABEL_LENGTH:
                label += "…"
            if labels.count(full_label) > 1 or label in choices:
                label = f"{label} ({user.id})"
            choices[label] = user.id
        self._choices = choices
        self._attr_options = list(choices)
        self._account_id, self._match = account, match
        self._attr_current_option = next(
            (label for label, value in choices.items() if value == account),
            UNASSIGNED_LABEL,
        )
        self._attr_translation_placeholders = {"name": self._slot_label}

    async def async_select_option(self, option: str) -> None:
        if not self.available or option not in self._choices:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="mapping_unavailable"
            )
        account = self._choices[option]
        users = await self.manager.name_accounts.users()
        if account is not None and account not in users:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="account_unavailable"
            )
        self.manager.name_accounts.set_override(
            self.binding.registry_id,
            self.reported_name,
            account,
        )
        await self.async_update()
        self.async_write_ha_state()


class MatterHubSlotSelect(ConnectorSelect):
    _attr_should_poll = True
    _attr_translation_key = "matter_slot"
    _attr_icon = "mdi:link-variant"

    def __init__(
        self,
        manager: Manager,
        entry: ConfigEntry[Manager],
        binding: Binding,
        credential: Credential,
    ):
        super().__init__(manager, entry, binding)
        self.credential_id = credential.registry_id
        self._kind = credential.kind
        self._unique = credential.unique_id
        self._attr_unique_id = (
            f"matter_slot_{binding.registry_id}_{credential.registry_id}"
        )
        self._choices: dict[str, int | None] = {UNLINKED: None}
        self._attr_options = [UNLINKED]
        self._attr_current_option = UNLINKED
        self._attr_translation_placeholders = {
            "name": credential.name.strip() or credential.kind,
        }

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        current = self.manager.credential(self.binding, self.credential_id)
        return {
            "lock_entity_id": self._lock_id,
            "credential_kind": self._kind,
            "reported_name": current.name if current else None,
            "matter_slot": self.manager.name_accounts.linked_slot(
                self.binding.registry_id, self.credential_id
            ),
        }

    async def async_update(self) -> None:
        current = self.manager.credential(self.binding, self.credential_id)
        if current:
            self._kind = current.kind
            self._unique = current.unique_id
        slots = await self.manager.matterhub.slots_for(self.binding.lock_id)
        choices: dict[str, int | None] = {UNLINKED: None}
        if slots:
            for item in slots:
                label = item.name.strip() if item.name.strip() else f"Slot {item.slot}"
                if label in choices:
                    label = f"{label} ({item.slot})"
                choices[label] = item.slot
        self._choices = choices
        self._attr_options = list(choices)
        linked = self.manager.name_accounts.linked_slot(
            self.binding.registry_id, self.credential_id
        )
        if linked is None and slots and current and current.name.strip():
            matches = [
                item
                for item in slots
                if item.name.strip().casefold() == current.name.strip().casefold()
            ]
            if len(matches) == 1:
                try:
                    self.manager.name_accounts.set_slot(
                        self.binding.registry_id,
                        self.credential_id,
                        matches[0].slot,
                    )
                except ValueError:
                    matches = []
                else:
                    linked = matches[0].slot
        self._attr_current_option = next(
            (label for label, value in choices.items() if value == linked),
            UNLINKED,
        )
        shown = current.name.strip() if current and current.name.strip() else self._kind
        self._attr_translation_placeholders = {"name": shown}

    async def async_select_option(self, option: str) -> None:
        current = self.manager.credential(self.binding, self.credential_id)
        if not self.available or option not in self._choices or current is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="mapping_unavailable"
            )
        try:
            await self.manager.link_matter_slot(
                self.binding, current, self._choices[option]
            )
        except (MatterHubError, ValueError) as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="slot_unavailable"
            ) from err
        await self.async_update()
        self.async_write_ha_state()
