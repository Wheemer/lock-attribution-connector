"""Restart display restoration never becomes operation evidence."""

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import State
from pytest_homeassistant.common import MockConfigEntry

from custom_components.lock_attribution.const import DOMAIN, EVENT_OPERATION
from tests.test_name_accounts import keypad, user


@pytest.mark.parametrize("invalid", [False, True])
async def test_restore_confirmed_display_without_replaying(hass, provider, invalid):
    alice = await user(hass, "Alice")
    attrs = {
        "lock_entity_id": provider[1].entity_id,
        "action": "lock.unlock",
        "person": "Alice",
        "source": "Home Assistant",
        "command_user_id": alice.id,
        "command_context_id": "original",
        "record_id": 42,
    }
    if invalid:
        attrs["lock_entity_id"] = "lock.other"
    previous = State("sensor.previous", "Alice (via Home Assistant)", attrs)
    events = []
    hass.bus.async_listen(EVENT_OPERATION, events.append)
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={})
    entry.add_to_hass(hass)
    with patch(
        "custom_components.lock_attribution.sensor.LastUnlockedBySensor.async_get_last_state",
        AsyncMock(return_value=previous),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    state = next(
        s for s in hass.states.async_all("sensor") if "last_unlocked" in s.entity_id
    )
    assert state.state == ("unknown" if invalid else "Alice (via Home Assistant)")
    assert not events
    assert not entry.runtime_data.journal.latest
    if not invalid:
        assert state.context.user_id == alice.id
        assert state.attributes["last_unlock_at"] == previous.last_updated.isoformat()
        assert state.attributes["command_context_id"] == "original"
    await keypad(hass, provider[2], "Guest")
    state = hass.states.get(state.entity_id)
    assert state.state == "Guest (via Keypad)"
    assert state.context.user_id is None
    assert "last_unlock_at" not in state.attributes
    await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("value", ["unknown", "unavailable", "Wrong name"])
async def test_invalid_restore_values_are_not_confirmation(
    hass, manager, provider, value
):
    from custom_components.lock_attribution.sensor import LastUnlockedBySensor

    binding = next(iter(manager.bindings.values()))
    sensor = LastUnlockedBySensor(manager, binding)
    state = State(
        "sensor.old",
        value,
        {
            "lock_entity_id": binding.lock_id,
            "action": "lock.unlock",
            "person": "Alice",
            "source": "Keypad",
        },
    )
    assert not sensor._valid_snapshot(state)


async def test_unknown_cache_recovers_latest_confirmed_history(hass, provider):
    from datetime import timedelta
    from types import SimpleNamespace

    from homeassistant.util import dt as dt_util

    older = State(
        "sensor.old",
        "Alice (via Keypad)",
        {
            "lock_entity_id": provider[1].entity_id,
            "action": "lock.unlock",
            "person": "Alice",
            "source": "Keypad",
        },
        last_updated=dt_util.utcnow() - timedelta(hours=2),
    )
    newer = State(
        "sensor.old",
        "Guest (via Keypad)",
        {
            "lock_entity_id": provider[1].entity_id,
            "action": "lock.unlock",
            "person": "Guest",
            "source": "Keypad",
        },
    )
    unknown = State("sensor.old", "unknown")
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={})
    entry.add_to_hass(hass)

    # Registry supplies the final entity id; the executor result keys must follow it.
    async def history_for_entity(job):
        return {job.args[2]: [older, unknown, newer]}

    hass.data["recorder"] = object()
    with (
        patch(
            "custom_components.lock_attribution.sensor.LastUnlockedBySensor.async_get_last_state",
            AsyncMock(return_value=unknown),
        ),
        patch(
            "homeassistant.components.recorder.get_instance",
            return_value=SimpleNamespace(async_add_executor_job=history_for_entity),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    state = next(
        s for s in hass.states.async_all("sensor") if "last_unlocked" in s.entity_id
    )
    assert state.state == "Guest (via Keypad)"
    assert state.attributes["last_unlock_at"] == newer.last_updated.isoformat()
    assert not entry.runtime_data.journal.latest
    hass.data.pop("recorder")
    await hass.config_entries.async_unload(entry.entry_id)
