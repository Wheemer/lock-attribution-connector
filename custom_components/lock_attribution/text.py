"""Editable credential names on the connector device, written back to TTLock BLE."""

from __future__ import annotations

from typing import Any

from homeassistant.components.text import TextEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .manager import Manager
from .models import Binding, Credential
from .name_accounts import MAX_CREDENTIAL_NAME

KIND_LABELS = {
    "passcode": "Passcode",
    "card": "Card",
    "fingerprint": "Fingerprint",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry[Manager],
    async_add_entities: AddEntitiesCallback,
) -> None:
    manager = entry.runtime_data
    added: set[tuple[str, str]] = set()

    @callback
    def discover() -> None:
        entities = []
        for binding in manager.bindings.values():
            for credential in manager.credentials_for(binding):
                identity = (binding.registry_id, credential.registry_id)
                if identity not in added:
                    added.add(identity)
                    entities.append(
                        CredentialNameText(manager, entry, binding, credential)
                    )
        if entities:
            async_add_entities(entities, update_before_add=True)

    entry.async_on_unload(manager.subscribe(discover))
    discover()


class CredentialNameText(TextEntity):
    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "credential_name"
    _attr_native_max = MAX_CREDENTIAL_NAME
    _attr_icon = "mdi:form-textbox"

    def __init__(
        self,
        manager: Manager,
        entry: ConfigEntry[Manager],
        binding: Binding,
        credential: Credential,
    ):
        self.manager = manager
        self.entry = entry
        self.binding = binding
        self.credential_id = credential.registry_id
        self._kind = credential.kind
        self._unique = credential.unique_id
        self._attr_unique_id = (
            f"credential_name_{binding.registry_id}_{credential.registry_id}"
        )
        self._attr_native_value = credential.name
        self._lock_id = binding.lock_id
        self._attr_translation_placeholders = {
            "kind": credential.label or KIND_LABELS.get(credential.kind, "Credential")
        }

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
            and self.manager.credential(self.binding, self.credential_id)
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        current = self.manager.credential(self.binding, self.credential_id)
        return {
            "lock_entity_id": self._lock_id,
            "credential_kind": self._kind,
            "source_entity_id": current.entity_id if current else None,
            "matter_slot": self.manager.name_accounts.linked_slot(
                self.binding.registry_id, self.credential_id
            ),
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.manager.subscribe(self._refresh))

    @callback
    def _refresh(self) -> None:
        self.async_schedule_update_ha_state(force_refresh=True)

    async def async_update(self) -> None:
        current = self.manager.credential(self.binding, self.credential_id)
        if current:
            self._kind = current.kind
            self._unique = current.unique_id
            self._attr_native_value = current.name
        lock = er.async_get(self.hass).async_get(self.binding.registry_id)
        self._lock_id = lock.entity_id if lock else self.binding.lock_id
        kind = current.kind if current else self._kind
        self._attr_translation_placeholders = {
            "kind": (
                current.label
                if current and current.label
                else KIND_LABELS.get(kind, "Credential")
            )
        }

    async def async_set_value(self, value: str) -> None:
        current = self.manager.credential(self.binding, self.credential_id)
        if not self.available or current is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="credential_unavailable"
            )
        try:
            await self.manager.rename_credential(self.binding, current, value)
        except ValueError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_credential_name"
            ) from err
        except Exception as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="name_write_failed"
            ) from err
        await self.async_update()
        self.async_write_ha_state()
