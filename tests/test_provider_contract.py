"""Real HA + actual #203 provider + actual #583 sender; BLE alone is mocked."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest
from homeassistant.auth.const import GROUP_ID_USER
from homeassistant.core import Context
from homeassistant.helpers.dispatcher import async_dispatcher_send
from pytest_homeassistant.common import MockConfigEntry

from custom_components.lock_attribution.const import DOMAIN

pytestmark = pytest.mark.skipif(
    not os.environ.get("TTLOCK_TEST_SOURCE"),
    reason="Set TTLOCK_TEST_SOURCE to the #203 checkout",
)


async def record(
    hass, sample_virtual_key, *, record_id, uid=42, record_type=None, password=None
):
    from custom_components.ttlock_ble.connection import log_signal
    from ttlock_ble import LogEntry, LogOperate

    async_dispatcher_send(
        hass,
        log_signal(sample_virtual_key.lockMac),
        LogEntry(
            record_number=100 + (record_id or 0),
            record_id=record_id,
            uid=uid,
            record_type=record_type or LogOperate.MOBILE_UNLOCK,
            operate_date=None,
            lock_battery=80,
            password=password,
        ),
    )
    await hass.async_block_till_done()


@pytest.fixture
async def connector(hass, setup_integration):
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.bindings
    yield entry.runtime_data
    await hass.config_entries.async_unload(entry.entry_id)


async def test_real_provider_confirms_exact_call_and_preserves_ha_and_keypad_names(
    hass, connector, sample_virtual_key, mock_ttlock_connection, hass_admin_user
):
    from custom_components.ttlock_ble.credential_store import async_get_credential_store
    from custom_components.ttlock_ble.credential_type import TtlockBleCredentialType
    from custom_components.ttlock_ble.data import TtlockBleKnownCredential
    from ttlock_ble import LockCommandResult, LogOperate

    lock_id = next(iter(connector.bindings))
    user = await hass.auth.async_create_user("Alice", group_ids=[GROUP_ID_USER])
    mock_ttlock_connection.async_unlock.return_value = LockCommandResult(
        uid=42, record_id=7
    )
    context = Context(user_id=user.id)
    await hass.services.async_call(
        "lock", "unlock", {"entity_id": lock_id}, blocking=True, context=context
    )
    assert connector.report(lock_id, "lock.unlock", context.id, user.id, "Google") == {
        "accepted": True
    }
    # Wrong acknowledgement ID cannot confirm the observed command.
    await record(hass, sample_virtual_key, record_id=8)
    assert connector.journal.latest.get(lock_id) is None or (
        connector.journal.latest[lock_id].display != "Google"
    )
    await record(hass, sample_virtual_key, record_id=7)
    assert connector.journal.latest[lock_id].display == "Google"
    assert mock_ttlock_connection.async_unlock.await_count == 1
    store = await async_get_credential_store(hass)
    credential = TtlockBleKnownCredential.from_passcode(
        sample_virtual_key.lockMac, "123456"
    )
    store.async_add(sample_virtual_key.lockMac, credential)
    store.async_set_name(
        sample_virtual_key.lockMac,
        TtlockBleCredentialType.PASSCODE,
        credential.key,
        "Alice",
    )
    await record(
        hass,
        sample_virtual_key,
        record_id=None,
        uid=None,
        record_type=LogOperate.KEYBOARD_PASSWORD_UNLOCK,
        password="123456",
    )
    assert connector.journal.latest[lock_id].display == "Alice (via Keypad)"
    sensor = next(
        s
        for s in hass.states.async_all("sensor")
        if s.attributes.get("lock_entity_id") == lock_id
    )
    assert sensor.state == "Alice (via Keypad)"
    assert sensor.attributes["record_id"] is None
    assert sensor.attributes["event_identity"]
    assert sensor.attributes["command_context_id"] is None
    assert connector.report(lock_id, "lock.unlock", context.id, user.id, "Google") == {
        "accepted": True
    }
    assert hass.states.get(sensor.entity_id).state == "Alice (via Keypad)"
    assert "123456" not in str(sensor.as_dict())
    first_event = sensor.attributes["event_identity"]
    other = TtlockBleKnownCredential.from_passcode(sample_virtual_key.lockMac, "654321")
    store.async_add(sample_virtual_key.lockMac, other)
    store.async_set_name(
        sample_virtual_key.lockMac, TtlockBleCredentialType.PASSCODE, other.key, "Bob"
    )
    await record(
        hass,
        sample_virtual_key,
        record_id=None,
        uid=None,
        record_type=LogOperate.KEYBOARD_PASSWORD_UNLOCK,
        password="654321",
    )
    current = hass.states.get(sensor.entity_id)
    assert current.state == "Bob (via Keypad)"
    assert current.attributes["event_identity"] != first_event
    await record(
        hass,
        sample_virtual_key,
        record_id=None,
        uid=None,
        record_type=LogOperate.ERROR_PASSWORD_UNLOCK,
        password="999999",
    )
    assert hass.states.get(sensor.entity_id).state == "Bob (via Keypad)"
    assert connector.report(lock_id, "lock.unlock", context.id, user.id, "Google") == {
        "accepted": True
    }
    assert hass.states.get(sensor.entity_id).state == "Bob (via Keypad)"
    assert "654321" not in str(hass.states.get(sensor.entity_id).as_dict())


@pytest.mark.skipif(
    not os.environ.get("MATTERHUB_TEST_SOURCE"),
    reason="Set MATTERHUB_TEST_SOURCE to #583 checkout",
)
async def test_actual_583_sender_with_non_admin_actual_203_provider(
    hass,
    connector,
    sample_virtual_key,
    mock_ttlock_connection,
    hass_admin_user,
    hass_ws_client,
):
    from ttlock_ble import LockCommandResult

    bridge = await hass.auth.async_create_user("Bridge", group_ids=[GROUP_ID_USER])
    assert not bridge.is_admin
    refresh = await hass.auth.async_create_refresh_token(
        bridge, client_id="http://test.local"
    )
    token = hass.auth.async_create_access_token(refresh)
    client = await hass_ws_client(hass, token)
    lock_id = next(iter(connector.bindings))
    mock_ttlock_connection.async_unlock.return_value = LockCommandResult(
        uid=42, record_id=7
    )
    project = Path(__file__).parents[1]
    matter = Path(os.environ["MATTERHUB_TEST_SOURCE"])
    name = "lock-attribution-583-203-test"
    process = await asyncio.create_subprocess_exec(
        "docker",
        "run",
        "--rm",
        "--name",
        name,
        "--label",
        "codex.task=lock-attribution-connector",
        "--network",
        "host",
        "-v",
        f"{project}:/connector:ro",
        "-v",
        f"{matter}:/matter:ro",
        "-w",
        "/matter",
        "-e",
        "MATTERHUB_SOURCE=/matter",
        "-e",
        f"TEST_WS_URL={client._response.url}",
        "-e",
        f"TEST_ACCESS_TOKEN={token}",
        "-e",
        f"TEST_LOCK={lock_id}",
        "node:24-bookworm",
        "node",
        "--import",
        "tsx",
        "/connector/tests/sender.mts",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:

        async def wait_command():
            while not mock_ttlock_connection.async_unlock.await_count:
                if process.returncode is not None:
                    out, err = await process.communicate()
                    raise AssertionError(f"Node sender exited: {out!r} {err!r}")
                await asyncio.sleep(0.01)

        await asyncio.wait_for(wait_command(), 15)
        # The source report is accepted for the observed command; display still
        # waits for this actual provider record.
        await asyncio.sleep(0.1)
        await record(hass, sample_virtual_key, record_id=7)
        out, err = await asyncio.wait_for(process.communicate(), 15)
        assert process.returncode == 0, err.decode()
        assert json.loads(out)["accepted"] is True
        assert json.loads(out)["pending_reports"] == 0
        assert connector.journal.latest[lock_id].display == "Google"
        sensor = next(
            state
            for state in hass.states.async_all("sensor")
            if state.attributes.get("lock_entity_id") == lock_id
        )
        assert sensor.state == "Google"
        assert mock_ttlock_connection.async_unlock.await_count == 1
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
        cleanup = await asyncio.create_subprocess_exec(
            "docker",
            "rm",
            "-f",
            name,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await cleanup.wait()


async def test_lost_ack_keeps_ha_person_through_actual_provider_and_connector(
    hass, connector, sample_virtual_key, mock_ttlock_connection
):
    from homeassistant.exceptions import HomeAssistantError
    from ttlock_ble import LockCommandResult
    from ttlock_ble.exceptions import LinkLostError

    lock_id = next(iter(connector.bindings))
    user = await hass.auth.async_create_user("Alice", group_ids=[GROUP_ID_USER])
    context = Context(user_id=user.id)
    error = LinkLostError("control reply lost")
    error.command_identity = LockCommandResult(uid=42, record_id=7)
    mock_ttlock_connection.async_unlock.side_effect = error
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "lock", "unlock", {"entity_id": lock_id}, blocking=True, context=context
        )
    assert lock_id not in connector.journal.latest
    await record(hass, sample_virtual_key, record_id=7)
    operation = connector.journal.latest[lock_id]
    assert operation.display == "Alice (via Home Assistant)"
    assert operation.context_id == context.id
    assert operation.user_id == user.id
    sensor = next(
        s
        for s in hass.states.async_all("sensor")
        if s.attributes.get("lock_entity_id") == lock_id
    )
    assert sensor.state == "Alice (via Home Assistant)"
    assert sensor.attributes["command_context_id"] == context.id
    assert sensor.context.user_id == user.id
    assert sensor.attributes["account_user_id"] == user.id
    await record(hass, sample_virtual_key, record_id=8)
    latest = hass.states.get(sensor.entity_id)
    assert latest.state == "Bluetooth"
    assert latest.attributes["command_context_id"] is None
    assert latest.attributes["person"] is None
    mock_ttlock_connection.async_unlock.assert_awaited_once()


async def test_actual_provider_reported_name_matches_without_ttlock_account_feature(
    hass, connector, sample_virtual_key
):
    from custom_components.ttlock_ble.credential_store import async_get_credential_store
    from custom_components.ttlock_ble.credential_type import TtlockBleCredentialType
    from custom_components.ttlock_ble.data import TtlockBleKnownCredential
    from ttlock_ble import LogOperate

    account = await hass.auth.async_create_user(
        "Account display", group_ids=[GROUP_ID_USER]
    )
    store = await async_get_credential_store(hass)
    credential = TtlockBleKnownCredential.from_passcode(
        sample_virtual_key.lockMac, "123456"
    )
    store.async_add(sample_virtual_key.lockMac, credential)
    store.async_set_name(
        sample_virtual_key.lockMac,
        TtlockBleCredentialType.PASSCODE,
        credential.key,
        "Different credential name",
    )
    binding = next(iter(connector.bindings.values()))
    hass.config_entries.async_update_entry(
        connector.name_accounts.entry,
        options={
            "name_accounts": {
                binding.registry_id: {"Different credential name": account.id}
            }
        },
    )
    await record(
        hass,
        sample_virtual_key,
        record_id=None,
        uid=None,
        record_type=LogOperate.KEYBOARD_PASSWORD_UNLOCK,
        password="123456",
    )
    lock_id = next(iter(connector.bindings))
    sensor = next(
        s
        for s in hass.states.async_all("sensor")
        if s.attributes.get("lock_entity_id") == lock_id
    )
    assert sensor.state == "Different credential name (via Keypad)"
    assert sensor.context.user_id == account.id
    assert sensor.attributes["account_user_id"] == account.id
    assert sensor.attributes["command_user_id"] is None
    assert "123456" not in str(sensor.as_dict())
