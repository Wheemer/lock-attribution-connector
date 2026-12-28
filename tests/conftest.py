"""HA fixtures and optional tests against the real #203 provider checkout."""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.lock_attribution.manager import Manager

os.environ.setdefault("LOCK_ATTRIBUTION_DISABLE_MATTERHUB", "1")

pytest_plugins = []
if source := os.environ.get("TTLOCK_TEST_SOURCE"):
    import custom_components

    custom_components.__path__.append(str(Path(source) / "custom_components"))
    spec = importlib.util.spec_from_file_location(
        "ttlock203_fixtures", Path(source) / "tests/conftest.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    pytest_plugins.append(spec.name)


@pytest.fixture
async def provider(hass):
    entry = MockConfigEntry(domain="ttlock_ble", unique_id="provider", data={})
    entry.add_to_hass(hass)
    entry._async_set_state(hass, ConfigEntryState.LOADED, None)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("ttlock_ble", "fixture-lock")}
    )
    registry = er.async_get(hass)
    lock = registry.async_get_or_create(
        "lock", "ttlock_ble", "lock-fixture", config_entry=entry, device_id=device.id
    )
    log = registry.async_get_or_create(
        "event", "ttlock_ble", "log-fixture", config_entry=entry, device_id=device.id
    )
    hass.states.async_set(lock.entity_id, "locked")
    hass.states.async_set(
        log.entity_id, "unknown", {"event_types": ["lock", "unlock", "unlock_failed"]}
    )
    await hass.async_block_till_done()
    yield entry, lock, log
    entry._async_set_state(hass, ConfigEntryState.NOT_LOADED, None)


@pytest.fixture
async def manager(hass, provider):
    manager = Manager(hass)
    manager.start()
    yield manager
    await manager.stop()
