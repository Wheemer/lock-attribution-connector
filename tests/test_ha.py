"""Registry discovery, authenticated WebSockets, sensors and lifecycle."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from homeassistant.auth.const import GROUP_ID_READ_ONLY, GROUP_ID_USER
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.lock_attribution.const import (
    DOMAIN,
    EVENT_OPERATION,
    EVENT_UPDATED,
)
from custom_components.lock_attribution.websocket import register


async def publish(hass, log, *, state=None, **changes):
    attrs = {
        "event_types": ["lock", "unlock", "unlock_failed"],
        "event_type": "unlock",
        "record_type": "mobile_unlock",
        "record_id": 7,
        "uid": 42,
        "command_context_id": "ctx",
        "command_user_id": "caller",
        "credential_type": "app",
        **changes,
    }
    old = hass.states.get(log.entity_id)
    value = state or ("record-1" if old.state != "record-1" else "record-2")
    hass.states.async_set(log.entity_id, value, attrs)
    await hass.async_block_till_done()


async def observe(hass, lock, context="ctx", user="caller", service="unlock"):
    hass.bus.async_fire(
        "call_service",
        {
            "domain": "lock",
            "service": service,
            "service_data": {
                "entity_id": lock.entity_id,
                "code": "synthetic-pin-do-not-retain",
            },
        },
        context=Context(id=context, user_id=user),
    )
    await hass.async_block_till_done()


async def test_automatic_discovery_and_no_pin_retention(hass, manager, provider):
    _, lock, log = provider
    assert list(manager.bindings) == [lock.entity_id]
    await observe(hass, lock)
    assert "synthetic-pin" not in str(manager.journal.commands)
    assert manager.report(
        lock.entity_id, "lock.unlock", "ctx", "caller", "Arbitrary controller"
    ) == {"accepted": True}
    await publish(hass, log)
    assert manager.report(
        lock.entity_id, "lock.unlock", "ctx", "caller", "Arbitrary controller"
    ) == {"accepted": True}
    assert manager.journal.latest[lock.entity_id].display == "Arbitrary controller"


async def test_unload_invalidates_evidence_and_reload_does_not_replay_history(
    hass, manager, provider
):
    entry, lock, log = provider
    await observe(hass, lock)
    await publish(hass, log)
    entry._async_set_state(hass, ConfigEntryState.UNLOAD_IN_PROGRESS, None)
    await hass.async_block_till_done()
    assert (
        not manager.bindings
        and not manager.journal.commands
        and not manager.journal.latest
    )
    entry._async_set_state(hass, ConfigEntryState.LOADED, None)
    await hass.async_block_till_done()
    assert lock.entity_id in manager.bindings
    assert not manager.journal.latest
    assert manager.report(lock.entity_id, "lock.unlock", "ctx", "caller", "Google") == {
        "accepted": False
    }


async def test_ambiguous_registry_pair_is_not_advertised(hass, manager, provider):
    entry, lock, log = provider
    er.async_get(hass).async_get_or_create(
        "event",
        "ttlock_ble",
        "second-event",
        config_entry=entry,
        device_id=lock.device_id,
    )
    await hass.async_block_till_done()
    assert not manager.bindings


async def test_late_source_never_overwrites_keypad_user_and_duplicate_report_emits_once(
    hass, manager, provider
):
    _, lock, log = provider
    events = []
    corrections = []
    hass.bus.async_listen(EVENT_OPERATION, events.append)
    hass.bus.async_listen(EVENT_UPDATED, corrections.append)
    await observe(hass, lock)
    await publish(hass, log)
    await publish(
        hass,
        log,
        record_id=8,
        record_type="keyboard_password_unlock",
        credential_type="passcode",
        credential_name="Alice",
        command_context_id=None,
        command_user_id=None,
    )
    assert manager.journal.latest[lock.entity_id].display == "Alice (via Keypad)"
    for _ in range(2):
        assert manager.report(
            lock.entity_id, "lock.unlock", "ctx", "caller", "Google"
        ) == {"accepted": True}
    await hass.async_block_till_done()
    assert len(events) == 2 and len(corrections) == 1
    assert all(event.context.user_id is None for event in events + corrections)
    assert manager.journal.latest[lock.entity_id].display == "Alice (via Keypad)"


async def test_metadata_only_or_restored_events_do_not_create_operations(
    hass, manager, provider
):
    _, lock, log = provider
    await publish(hass, log, restored=True)
    assert not manager.journal.latest
    state = hass.states.get(log.entity_id)
    hass.states.async_set(
        log.entity_id, state.state, {**state.attributes, "restored": False}
    )
    await hass.async_block_till_done()
    assert not manager.journal.latest


async def test_real_non_admin_websocket_and_permissions(
    hass, manager, provider, hass_ws_client, hass_admin_user
):
    _, lock, log = provider
    bridge = await hass.auth.async_create_user("Bridge", group_ids=[GROUP_ID_USER])
    assert not bridge.is_admin
    refresh = await hass.auth.async_create_refresh_token(
        bridge, client_id="http://test.local"
    )
    token = hass.auth.async_create_access_token(refresh)
    client = await hass_ws_client(hass, token)
    hass.data[DOMAIN] = manager
    assert register(hass)
    await client.send_json(
        {"id": 1, "type": "lock_attribution/capabilities", "version": 1}
    )
    result = await client.receive_json()
    assert result["success"] and result["result"]["entities"] == [lock.entity_id]
    await observe(hass, lock, user=bridge.id)
    report = {
        "type": "lock_attribution/report",
        "version": 1,
        "entity_id": lock.entity_id,
        "action": "lock.unlock",
        "context_id": "ctx",
        "source": "Orbit Home",
    }
    await client.send_json({"id": 2, **report})
    assert (await client.receive_json())["result"] == {"accepted": True}
    await publish(hass, log, command_user_id=bridge.id)
    await client.send_json({"id": 3, **report})
    assert (await client.receive_json())["result"] == {"accepted": True}
    reader = await hass.auth.async_create_user("Reader", group_ids=[GROUP_ID_READ_ONLY])
    refresh = await hass.auth.async_create_refresh_token(
        reader, client_id="http://test.local"
    )
    denied = await hass_ws_client(hass, hass.auth.async_create_access_token(refresh))
    await denied.send_json(
        {"id": 1, "type": "lock_attribution/capabilities", "version": 1}
    )
    assert (await denied.receive_json())["result"]["entities"] == []
    await denied.send_json({"id": 2, **report})
    assert (await denied.receive_json())["result"] == {"accepted": False}


async def test_new_sensor_is_separate_and_updates_only_after_confirmed_unlock(
    hass, provider
):
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    _, lock, log = provider
    sensor = next(
        s for s in hass.states.async_all("sensor") if "last_unlocked_by" in s.entity_id
    )
    assert sensor.state == "unknown"
    await observe(hass, lock)
    await publish(
        hass,
        log,
        record_type="keyboard_password_unlock",
        credential_type="passcode",
        credential_name="Alice",
        command_context_id=None,
        command_user_id=None,
    )
    assert hass.states.get(sensor.entity_id).state == "Alice (via Keypad)"
    first = "2026-12-28T15:00:42.547+00:00"
    second = "2026-12-28T15:17:41.242+00:00"
    for record_id, when in ((9, first), (10, second)):
        await publish(
            hass,
            log,
            state=when,
            record_type="keyboard_password_unlock",
            credential_type="passcode",
            credential_name="Casey",
            record_id=record_id,
            command_context_id=None,
            command_user_id=None,
        )
    repeated = hass.states.get(sensor.entity_id).state
    assert repeated == "Casey (via Keypad)"
    assert hass.states.get(sensor.entity_id).attributes["record_id"] == 10
    await publish(
        hass,
        log,
        state="2026-12-28T15:02:22.000+00:00",
        event_type="lock",
        record_type="operate_ble_lock",
        record_id=11,
        command_context_id=None,
        command_user_id=None,
    )
    locked = hass.states.get(sensor.entity_id).state
    assert locked == "Bluetooth"
    assert hass.states.get(sensor.entity_id).attributes["action"] == "lock.lock"
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert DOMAIN not in hass.data


async def test_provider_unload_during_actor_lookup_cannot_replay_after_reload(
    hass, manager, provider
):
    import asyncio

    entry, lock, log = provider
    waiting = asyncio.Event()
    release = asyncio.Event()
    original = hass.auth.async_get_user

    async def get_user(user_id):
        waiting.set()
        await release.wait()
        return await original(user_id)

    with patch.object(hass.auth, "async_get_user", side_effect=get_user):
        hass.states.async_set(
            log.entity_id,
            "new-record",
            {
                "event_types": ["lock", "unlock"],
                "event_type": "unlock",
                "record_type": "mobile_unlock",
                "record_id": 9,
                "uid": 42,
                "command_context_id": "before-unload",
                "command_user_id": "caller",
            },
        )
        await asyncio.wait_for(waiting.wait(), 2)
        entry._async_set_state(hass, ConfigEntryState.UNLOAD_IN_PROGRESS, None)
        entry._async_set_state(hass, ConfigEntryState.LOADED, None)
        release.set()
        await hass.async_block_till_done()
    assert lock.entity_id in manager.bindings
    assert not manager.journal.latest


async def test_automation_call_without_user_is_still_home_assistant(
    hass, manager, provider
):
    _, lock, log = provider
    await observe(hass, lock, user=None)
    await publish(hass, log, command_user_id=None)
    assert manager.journal.latest[lock.entity_id].display == "Home Assistant"
    assert manager.report(
        lock.entity_id, "lock.unlock", "ctx", "some-account", "Google"
    ) == {"accepted": False}


async def test_lock_unavailable_withdraws_capability(hass, manager, provider):
    _, lock, _ = provider
    hass.states.async_set(lock.entity_id, "unavailable")
    await hass.async_block_till_done()
    assert not manager.bindings


async def test_registry_rename_preserves_sensor_identity_and_clears_old_command(
    hass, manager, provider
):
    _, lock, _ = provider
    await observe(hass, lock)
    old = manager.bindings[lock.entity_id]
    er.async_get(hass).async_update_entity(lock.entity_id, new_entity_id="lock.renamed")
    hass.states.async_remove(lock.entity_id)
    hass.states.async_set("lock.renamed", "locked")
    await hass.async_block_till_done()
    assert "lock.renamed" in manager.bindings
    assert manager.bindings["lock.renamed"].registry_id == old.registry_id
    assert not manager.journal.commands


async def test_receiver_schema_rejects_extra_credentials_and_other_versions(
    hass, manager, provider, hass_ws_client
):
    client = await hass_ws_client(hass)
    hass.data[DOMAIN] = manager
    assert register(hass)
    for number, message in enumerate(
        [
            {"type": "lock_attribution/capabilities", "version": 2},
            {
                "type": "lock_attribution/report",
                "version": 1,
                "entity_id": provider[1].entity_id,
                "action": "lock.unlock",
                "context_id": "ctx",
                "source": "Google",
                "code": "synthetic-pin",
            },
        ],
        1,
    ):
        await client.send_json({"id": number, **message})
        response = await client.receive_json()
        assert not response["success"] and response["error"]["code"] == "invalid_format"
    assert not manager.journal.commands


async def test_websocket_namespace_collision_does_not_replace_other_receiver(hass):
    from homeassistant.components import websocket_api

    def existing(*args):
        pass

    websocket_api.async_register_command(
        hass, "lock_attribution/report", existing, False
    )
    assert not register(hass)
    assert hass.data[websocket_api.DOMAIN]["lock_attribution/report"][0] is existing


async def test_config_flow_is_single_instance_and_has_no_connection_fields(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert result["step_id"] == "user" and not result["data_schema"].schema
    with patch(
        "custom_components.lock_attribution.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] == "create_entry"
    assert result["data"] == {}
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert result["type"] == "abort" and result["reason"] == "already_configured"


async def test_failed_service_never_becomes_confirmed_and_reports_do_not_repeat_it(
    hass, manager, provider
):
    from homeassistant.exceptions import HomeAssistantError

    _, lock, _ = provider
    calls = []

    async def fail(call):
        calls.append(call.context.id)
        raise HomeAssistantError("Device refused the command")

    hass.services.async_register("lock", "unlock", fail)
    try:
        await hass.services.async_call(
            "lock",
            "unlock",
            {"entity_id": lock.entity_id},
            blocking=True,
            context=Context(id="failed", user_id="caller"),
        )
    except HomeAssistantError:
        pass
    await hass.async_block_till_done()
    for _ in range(5):
        manager.report(lock.entity_id, "lock.unlock", "failed", "caller", "Google")
    assert calls == ["failed"]
    assert not manager.journal.latest


async def test_generic_host_accepts_a_different_provider_without_ttlock_routing(hass):
    from homeassistant.helpers import device_registry as dr

    from custom_components.lock_attribution.manager import Manager
    from custom_components.lock_attribution.models import Binding, Evidence

    entry = MockConfigEntry(domain="example_lock_provider", data={})
    entry.add_to_hass(hass)
    entry._async_set_state(hass, ConfigEntryState.LOADED, None)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(entry.domain, "other-lock")}
    )
    registry = er.async_get(hass)
    lock = registry.async_get_or_create(
        "lock", entry.domain, "other-lock", config_entry=entry, device_id=device.id
    )
    log = registry.async_get_or_create(
        "event", entry.domain, "other-event", config_entry=entry, device_id=device.id
    )
    hass.states.async_set(lock.entity_id, "locked")
    hass.states.async_set(log.entity_id, "unknown")

    class ExampleProvider:
        domain = "example_lock_provider"

        def discover(self, hass):
            return [
                Binding(
                    lock.entity_id, log.entity_id, lock.id, device.id, entry.entry_id
                )
            ]

        def credential_names(self, hass, binding):
            return set()

        def decode(self, attributes, *, context_user_id=None):
            return Evidence(
                "lock.unlock", 999, 12, "ctx", "caller", None, "Home Assistant", True
            )

    manager = Manager(hass, providers=(ExampleProvider(),))
    manager.start()
    try:
        await observe(hass, lock)
        await publish(hass, log)
        assert manager.report(
            lock.entity_id, "lock.unlock", "ctx", "caller", "Any controller"
        ) == {"accepted": True}
        assert manager.journal.latest[lock.entity_id].display == "Any controller"
    finally:
        await manager.stop()
        entry._async_set_state(hass, ConfigEntryState.NOT_LOADED, None)


async def test_disabled_lock_withdraws_binding_and_pending_command(
    hass, manager, provider
):
    _, lock, _ = provider
    await observe(hass, lock)
    er.async_get(hass).async_update_entity(
        lock.entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert not manager.bindings and not manager.journal.commands
    assert manager.report(lock.entity_id, "lock.unlock", "ctx", "caller", "Google") == {
        "accepted": False
    }


async def test_keypad_without_id_updates_once_and_does_not_borrow_google_context(
    hass, manager, provider
):
    _, lock, log = provider
    operations = []
    hass.bus.async_listen(EVENT_OPERATION, operations.append)
    await observe(hass, lock)
    await publish(hass, log)
    await publish(
        hass,
        log,
        record_id=None,
        uid=None,
        record_type="keyboard_password_unlock",
        credential_type="passcode",
        credential_name="Alice",
    )
    latest = manager.journal.latest[lock.entity_id]
    assert latest.display == "Alice (via Keypad)"
    assert latest.context_id is None and latest.user_id is None
    assert latest.attributes()["record_id"] is None
    assert len(operations) == 2
    state = hass.states.get(log.entity_id)
    hass.states.async_set(
        log.entity_id, state.state, {**state.attributes, "battery": 75}
    )
    await hass.async_block_till_done()
    assert len(operations) == 2
    assert manager.report(lock.entity_id, "lock.unlock", "ctx", "caller", "Google") == {
        "accepted": True
    }
    assert manager.journal.latest[lock.entity_id] is latest
    await publish(
        hass,
        log,
        record_id=None,
        uid=None,
        record_type="error_password_unlock",
        event_type="unlock_failed",
        credential_type="passcode",
        credential_name="Wrong PIN",
    )
    assert manager.journal.latest[lock.entity_id] is latest
    assert len(operations) == 2


@pytest.fixture
async def account_sensor(hass, provider):
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    sensor = next(
        s for s in hass.states.async_all("sensor") if "last_unlocked_by" in s.entity_id
    )
    yield entry.runtime_data, sensor.entity_id
    await hass.config_entries.async_unload(entry.entry_id)


async def test_verified_ha_account_badge_and_no_periodic_context_churn(
    hass, provider, account_sensor
):
    manager, sensor_id = account_sensor
    _, lock, log = provider
    user = await hass.auth.async_create_user("Alice", group_ids=[GROUP_ID_USER])
    await observe(hass, lock, user=user.id)
    await publish(hass, log, command_user_id=user.id)
    state = hass.states.get(sensor_id)
    assert state.state == "Alice (via Home Assistant)"
    assert state.context.user_id == user.id
    assert state.context.parent_id == "ctx"
    assert state.attributes["account_user_id"] == user.id
    manager.notify()
    await hass.async_block_till_done()
    assert hass.states.get(sensor_id).context.id == state.context.id
    assert manager.report(lock.entity_id, "lock.unlock", "ctx", user.id, "Google") == {
        "accepted": True
    }
    await hass.async_block_till_done()
    state = hass.states.get(sensor_id)
    assert state.state == "Google"
    assert state.context.user_id is None
    assert state.attributes["account_user_id"] is None


@pytest.mark.parametrize("mapped_account", ["active", "inactive", "missing"])
async def test_keypad_badge_uses_explicit_provider_account_not_matching_name(
    hass, provider, account_sensor, mapped_account
):
    manager, sensor_id = account_sensor
    _, _, log = provider
    user = await hass.auth.async_create_user("Account name", group_ids=[GROUP_ID_USER])
    if mapped_account == "inactive":
        user.is_active = False
    actor_id = "nonexistent-account" if mapped_account == "missing" else user.id
    binding = next(iter(manager.bindings.values()))
    hass.config_entries.async_update_entry(
        manager.name_accounts.entry,
        options={
            "name_accounts": {
                binding.registry_id: {"Different credential name": actor_id}
            }
        },
    )
    hass.states.async_set(
        log.entity_id,
        "exact-keypad-occurrence",
        {
            "event_type": "unlock",
            "event_types": ["unlock", "lock", "unlock_failed"],
            "record_type": "keyboard_password_unlock",
            "credential_type": "passcode",
            "credential_name": "Different credential name",
        },
        context=Context(user_id=actor_id),
    )
    await hass.async_block_till_done()
    state = hass.states.get(sensor_id)
    assert state.state == "Different credential name (via Keypad)"
    expected = user.id if mapped_account == "active" else None
    assert state.context.user_id == expected
    assert state.attributes["account_user_id"] == expected
    assert state.attributes["command_context_id"] is None
    assert state.attributes["command_user_id"] is None


async def test_unique_name_automatches_and_unrelated_app_never_get_account_badge(
    hass, provider, account_sensor
):
    _, sensor_id = account_sensor
    _, _, log = provider
    user = await hass.auth.async_create_user("Alice", group_ids=[GROUP_ID_USER])
    await publish(
        hass,
        log,
        record_type="keyboard_password_unlock",
        credential_type="passcode",
        credential_name=user.name,
        command_context_id=None,
        command_user_id=None,
    )
    state = hass.states.get(sensor_id)
    assert state.state == "Alice (via Keypad)"
    assert state.context.user_id == user.id
    assert state.attributes["account_match"] == "automatic"
    await publish(hass, log, record_id=8, command_context_id=None, command_user_id=None)
    state = hass.states.get(sensor_id)
    assert state.state == "Bluetooth"
    assert state.context.user_id is None


async def test_unknown_next_operation_clears_previous_verified_account_badge(
    hass, provider, account_sensor
):
    _, sensor_id = account_sensor
    _, lock, log = provider
    user = await hass.auth.async_create_user("Alice", group_ids=[GROUP_ID_USER])
    await observe(hass, lock, user=user.id)
    await publish(hass, log, command_user_id=user.id)
    assert hass.states.get(sensor_id).context.user_id == user.id
    await publish(hass, log, record_id=8, command_context_id=None, command_user_id=None)
    assert hass.states.get(sensor_id).context.user_id is None
