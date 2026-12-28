"""Lock attribution connector lifecycle."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN
from .manager import Manager
from .websocket import register


async def async_setup(hass: HomeAssistant, _config: dict[str, Any]) -> bool:
    return register(hass)


def _async_restore_parent_device(hass: HomeAssistant, entry: ConfigEntry) -> None:
    devices = dr.async_get(hass)
    device = devices.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        name="Lock Attribution Connector",
        manufacturer="Lock Attribution Connector",
        model="Lock Attribution Connector",
    )
    entities = er.async_get(hass)
    old_devices = set()
    for entity in er.async_entries_for_config_entry(entities, entry.entry_id):
        if entity.platform == DOMAIN and entity.device_id != device.id:
            if entity.device_id:
                old_devices.add(entity.device_id)
            entities.async_update_entity(entity.entity_id, device_id=device.id)
    for device_id in old_devices:
        old = devices.async_get(device_id)
        if (
            old
            and old.config_entry_id == entry.entry_id
            and not er.async_entries_for_device(entities, device_id)
        ):
            devices.async_remove_device(device_id)
    for entity in list(er.async_entries_for_config_entry(entities, entry.entry_id)):
        unique = entity.unique_id or ""
        if entity.platform == DOMAIN and (
            entity.domain == "button" or unique.startswith("slot_heading_")
        ):
            entities.async_remove(entity.entity_id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry[Manager]) -> bool:
    _async_restore_parent_device(hass, entry)
    manager = entry.runtime_data = Manager(hass, entry=entry)
    hass.data[DOMAIN] = manager
    manager.start()

    async def options_updated(
        _hass: HomeAssistant, updated: ConfigEntry[Manager]
    ) -> None:
        updated.runtime_data.notify()

    entry.async_on_unload(entry.add_update_listener(options_updated))
    try:
        await hass.config_entries.async_forward_entry_setups(
            entry, ["sensor", "select", "text"]
        )
    except Exception:
        await manager.stop()
        hass.data.pop(DOMAIN, None)
        raise
    _async_restore_parent_device(hass, entry)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry[Manager]) -> bool:
    if not await hass.config_entries.async_unload_platforms(
        entry, ["sensor", "select", "text"]
    ):
        return False
    await entry.runtime_data.stop()
    hass.data.pop(DOMAIN, None)
    return True
