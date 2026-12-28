"""Native mapping controls live on the connector device and share one options store."""

from __future__ import annotations

import pytest
from homeassistant.const import EntityCategory
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.lock_attribution.const import DOMAIN
from tests.test_name_accounts import keypad, named_entity, user


@pytest.fixture
async def controls(hass, provider):
    alice = await user(hass, "Alice")
    bob = await user(hass, "Bob")
    named_entity(hass, provider, "Alice")
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    state = next(
        s
        for s in hass.states.async_all("select")
        if s.attributes.get("reported_name") == "Alice"
        and "account_match" in s.attributes
    )
    yield entry, entry.runtime_data, state.entity_id, alice, bob
    await hass.config_entries.async_unload(entry.entry_id)


async def choose(hass, entity_id, option):
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id, "option": option},
        blocking=True,
    )
    await hass.async_block_till_done()


async def test_native_select_belongs_only_to_connector_device(hass, provider, controls):
    entry, _, entity_id, alice, _ = controls
    registry = er.async_get(hass)
    item = registry.async_get(entity_id)
    assert item.config_entry_id == entry.entry_id
    assert item.entity_category == EntityCategory.CONFIG
    assert item.device_id != provider[1].device_id
    device = dr.async_get(hass).async_get(item.device_id)
    assert device.identifiers == {(DOMAIN, entry.entry_id)}
    assert device.name == "Lock Attribution Connector"
    state = hass.states.get(entity_id)
    assert state.state == "Alice"
    assert "Automatic" not in state.attributes["options"]
    assert state.attributes["account_user_id"] == alice.id
    assert "Unassigned" in state.attributes["options"]
    assert "Bob" in state.attributes["options"]


async def test_native_control_and_bulk_form_use_exact_same_saved_mapping(
    hass, provider, controls
):
    entry, manager, entity_id, alice, bob = controls
    binding = next(iter(manager.bindings.values()))
    await choose(hass, entity_id, "Bob")
    assert entry.options["name_accounts"] == {binding.registry_id: {"Alice": bob.id}}
    assert hass.states.get(entity_id).state == "Bob"
    result = await hass.config_entries.options.async_init(entry.entry_id)
    field = next(iter(result["data_schema"].schema))
    assert field.description["suggested_value"] == bob.id
    await hass.config_entries.options.async_configure(
        result["flow_id"], {"Alice": alice.id}
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "Alice"
    assert hass.states.get(entity_id).attributes["account_match"] == "manual"


async def test_unassigned_persists_and_automatic_resets_override(
    hass, provider, controls
):
    entry, manager, entity_id, alice, _ = controls
    binding = next(iter(manager.bindings.values()))
    await choose(hass, entity_id, "Unassigned")
    assert entry.options["name_accounts"][binding.registry_id]["Alice"] is None
    assert hass.states.get(entity_id).state == "Unassigned"
    assert entry.options["name_accounts"][binding.registry_id]["Alice"] is None


async def test_dropdown_changes_only_future_attribution_not_lock_or_names(
    hass, provider, controls
):
    _, _, entity_id, _, bob = controls
    before = {
        s.entity_id: s.state
        for s in hass.states.async_all()
        if s.entity_id.startswith(("lock.", "text."))
    }
    await choose(hass, entity_id, "Bob")
    after = {
        s.entity_id: s.state
        for s in hass.states.async_all()
        if s.entity_id.startswith(("lock.", "text."))
    }
    assert after == before
    assert all(
        s.state == "unknown"
        for s in hass.states.async_all("sensor")
        if "last_unlocked" in s.entity_id
    )
    await keypad(hass, provider[2], "Alice")
    sensor = next(
        s for s in hass.states.async_all("sensor") if "last_unlocked" in s.entity_id
    )
    assert sensor.state == "Alice (via Keypad)"
    assert sensor.context.user_id == bob.id


async def test_new_public_name_creates_control_on_same_connector_device(
    hass, provider, controls
):
    _, _, entity_id, _, _ = controls
    device_id = er.async_get(hass).async_get(entity_id).device_id
    named_entity(hass, provider, "Visitor", "another", translation_key="card_name")
    await hass.async_block_till_done()
    other = next(
        s
        for s in hass.states.async_all("select")
        if s.attributes.get("reported_name") == "Visitor"
        and "account_match" in s.attributes
    )
    assert er.async_get(hass).async_get(other.entity_id).device_id == device_id
    assert other.state == "Unassigned"


async def test_deactivated_account_cannot_be_selected_from_stale_options(
    hass, controls
):
    entry, _, entity_id, _, bob = controls
    before = dict(entry.options)
    bob.is_active = False
    with pytest.raises(ServiceValidationError):
        await choose(hass, entity_id, "Bob")
    assert dict(entry.options) == before


async def test_account_rename_updates_control_without_reassigning_id(hass, controls):
    _, _, entity_id, _, bob = controls
    await choose(hass, entity_id, "Bob")
    await hass.auth.async_update_user(bob, name="Robert")
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "Robert"
    assert state.attributes["account_user_id"] == bob.id


async def test_config_controls_can_be_edited_while_source_lock_is_offline(
    hass, provider, controls
):
    _, _, entity_id, _, _ = controls
    hass.states.async_set(provider[1].entity_id, "unavailable")
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state != "unavailable"
    await choose(hass, entity_id, "Unassigned")
    assert hass.states.get(entity_id).state == "Unassigned"


async def test_lock_entity_rename_keeps_select_identity_and_mapping(
    hass, provider, controls
):
    _, _, entity_id, _, bob = controls
    await choose(hass, entity_id, "Bob")
    old = provider[1].entity_id
    er.async_get(hass).async_update_entity(old, new_entity_id="lock.new_name")
    hass.states.async_remove(old)
    hass.states.async_set("lock.new_name", "locked")
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "Bob"
    assert state.attributes["lock_entity_id"] == "lock.new_name"
    assert state.attributes["account_user_id"] == bob.id


async def test_long_and_reserved_account_names_do_not_break_native_select(
    hass, controls
):
    _, _, entity_id, _, _ = controls
    reserved = await user(hass, "Unassigned")
    long = await user(hass, "L" * 300)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    reserved_label = next(o for o in state.attributes["options"] if reserved.id in o)
    assert reserved_label != "Unassigned"
    long_label = next(o for o in state.attributes["options"] if o.startswith("L"))
    assert len(long_label) < 255
    await choose(hass, entity_id, long_label)
    assert hass.states.get(entity_id).attributes["account_user_id"] == long.id


@pytest.mark.parametrize("name,duplicate", [("Guest", False), ("Sam", True)])
async def test_unmatched_and_ambiguous_names_keep_text_with_optional_override(
    hass, provider, controls, name, duplicate
):
    entry, manager, _, alice, _ = controls
    if duplicate:
        await user(hass, name)
        await user(hass, name)
    named_entity(hass, provider, name, "extra_" + name)
    await hass.async_block_till_done()
    state = next(
        s
        for s in hass.states.async_all("select")
        if s.attributes.get("reported_name") == name and "account_match" in s.attributes
    )
    assert state.state == "Unassigned"
    assert "Automatic" not in state.attributes["options"]
    assert state.attributes["account_user_id"] is None
    assert f"{name} (text only)" not in state.attributes["options"]
    await choose(hass, state.entity_id, "Unassigned")
    await keypad(hass, provider[2], name)
    sensor = next(
        s for s in hass.states.async_all("sensor") if "last_unlocked" in s.entity_id
    )
    assert sensor.state == f"{name} (via Keypad)"
    assert sensor.context.user_id is None
    await choose(hass, state.entity_id, "Alice")
    assert hass.states.get(state.entity_id).attributes["account_user_id"] == alice.id
    binding = next(iter(manager.bindings.values()))
    assert entry.options["name_accounts"][binding.registry_id][name] == alice.id


async def test_sensor_and_select_share_one_connector_device(hass, controls):
    entry, _, select_id, _, _ = controls
    registry = er.async_get(hass)
    own = [item for item in er.async_entries_for_config_entry(registry, entry.entry_id)]
    assert len({item.device_id for item in own}) == 1
    assert any(item.domain == "sensor" for item in own)
    assert any(item.domain == "text" for item in own)
    assert registry.async_get(select_id).device_id == own[0].device_id
    assert (
        len(dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)) == 1
    )


async def test_upgrade_moves_sensor_in_place_and_removes_only_orphan(hass, provider):
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={})
    entry.add_to_hass(hass)
    devices = dr.async_get(hass)
    legacy = devices.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={("ttlock_ble", "legacy-connector")},
        name="Lock Attribution Connector",
    )
    registry = er.async_get(hass)
    item = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "lock_attribution_" + provider[1].id,
        config_entry=entry,
        device_id=legacy.id,
        suggested_object_id="keep_history",
    )
    original_id, original_entity_id = item.id, item.entity_id
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    current = registry.async_get(original_entity_id)
    assert current.id == original_id
    assert current.device_id != legacy.id
    assert devices.async_get(legacy.id) is None
    assert devices.async_get(provider[1].device_id) is not None
    assert len(dr.async_entries_for_config_entry(devices, entry.entry_id)) == 1
    await hass.config_entries.async_unload(entry.entry_id)
