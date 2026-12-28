"""Editable name matches are distinct from verified command caller identity."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from homeassistant.auth.const import GROUP_ID_USER
from homeassistant.core import Context
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.lock_attribution.const import DOMAIN
from custom_components.lock_attribution.name_accounts import (
    MAX_SEEN_NAMES,
    NameAccounts,
)
from tests.test_ha import observe, publish


async def user(hass, name):
    return await hass.auth.async_create_user(name, group_ids=[GROUP_ID_USER])


@pytest.fixture
async def configured(hass, provider):
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=DOMAIN, data={}, options={"other_setting": True}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    yield entry, entry.runtime_data
    await hass.config_entries.async_unload(entry.entry_id)


def named_entity(
    hass, provider, name, key="first", *, domain="text", translation_key="passcode_name"
):
    entry, lock, _ = provider
    entity = er.async_get(hass).async_get_or_create(
        domain,
        "ttlock_ble",
        key,
        config_entry=entry,
        device_id=lock.device_id,
        translation_key=translation_key,
    )
    hass.states.async_set(entity.entity_id, name)
    return entity


def suggest(result):
    return {
        key.schema: key.description.get("suggested_value")
        for key in result["data_schema"].schema
    }


async def keypad(hass, log, name, number=7, *, source_user=None):
    attrs = {
        "event_types": ["unlock", "lock", "unlock_failed"],
        "event_type": "unlock",
        "record_type": "keyboard_password_unlock",
        "credential_type": "passcode",
        "credential_name": name,
    }
    hass.states.async_set(
        log.entity_id, f"record-{number}", attrs, context=Context(user_id=source_user)
    )
    await hass.async_block_till_done()


def combined(hass):
    return next(
        s for s in hass.states.async_all("sensor") if "last_unlocked_by" in s.entity_id
    )


async def test_unique_trimmed_case_insensitive_match(hass):
    account = await user(hass, " Alice ")
    names = NameAccounts(hass)
    assert names.resolve("lock-one", "alice", await names.users()) == (
        account.id,
        "automatic",
    )
    assert names.resolve("lock-one", "Alic", await names.users()) == (None, None)


async def test_duplicate_names_never_choose_an_arbitrary_account(hass):
    await user(hass, "Alice")
    await user(hass, "ALICE")
    names = NameAccounts(hass)
    assert names.resolve("lock-one", "alice", await names.users()) == (None, None)


@pytest.mark.parametrize("mode", ["inactive", "system", "removed"])
async def test_unusable_saved_accounts_never_fall_back_to_another_same_name(hass, mode):
    original = await user(hass, "Alice")
    await user(hass, "Alice")
    entry = MockConfigEntry(
        domain=DOMAIN, options={"name_accounts": {"lock-one": {"Alice": original.id}}}
    )
    names = NameAccounts(hass, entry)
    if mode == "inactive":
        original.is_active = False
    elif mode == "system":
        original.system_generated = True
    else:
        original.is_owner = False
        await hass.auth.async_remove_user(original)
    assert names.resolve("lock-one", "Alice", await names.users()) == (
        None,
        "unassigned",
    )


async def test_manual_override_and_explicit_unassigned_are_lock_scoped(hass):
    alice = await user(hass, "Alice")
    bob = await user(hass, "Bob")
    entry = MockConfigEntry(
        domain=DOMAIN,
        options={
            "name_accounts": {"first": {"Alice": bob.id}, "second": {"Alice": None}}
        },
    )
    names = NameAccounts(hass, entry)
    users = await names.users()
    assert names.resolve("first", "Alice", users) == (bob.id, "manual")
    assert names.resolve("second", "Alice", users) == (None, "unassigned")
    assert names.resolve("third", "Alice", users) == (alice.id, "automatic")


async def test_seen_name_cache_is_bounded_and_ignores_bad_names(hass):
    names = NameAccounts(hass)
    for value in ("", "\n", "a\x00b", "a" * 257):
        names.remember("one", value)
    assert not names.seen
    for i in range(MAX_SEEN_NAMES + 1):
        names.remember("one", f"name-{i}")
    assert len(names.seen["one"]) == MAX_SEEN_NAMES
    assert "name-0" not in names.seen["one"]


async def test_form_prepopulates_all_public_names_and_unique_account_matches(
    hass, provider, configured
):
    entry, manager = configured
    alice = await user(hass, "Alice")
    await user(hass, "Duplicate")
    await user(hass, "Duplicate")
    named_entity(hass, provider, "Alice")
    named_entity(hass, provider, "Duplicate", "second", translation_key="card_name")
    named_entity(hass, provider, "Visitor", "third", translation_key="fingerprint_name")
    named_entity(
        hass,
        provider,
        "not-a-credential",
        "other",
        translation_key="some_other_setting",
    )
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == "names"
    assert suggest(result) == {"Alice": alice.id, "Duplicate": "", "Visitor": ""}
    assert "not-a-credential" not in suggest(result)
    assert not entry.options.get("name_accounts")
    assert manager.bindings


async def test_edit_and_clear_are_saved_without_reloading_or_modifying_ttlock(
    hass, provider, configured
):
    entry, manager = configured
    alice = await user(hass, "Alice")
    bob = await user(hass, "Bob")
    original = named_entity(hass, provider, "Alice")
    before = hass.states.get(original.entity_id).state
    result = await hass.config_entries.options.async_init(entry.entry_id)
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"Alice": bob.id}
        )
    assert result["type"] == "create_entry"
    reload.assert_not_called()
    binding = next(iter(manager.bindings.values()))
    assert entry.options["name_accounts"][binding.registry_id] == {"Alice": bob.id}
    assert entry.options["other_setting"] is True
    assert hass.states.get(original.entity_id).state == before
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert suggest(result)["Alice"] == bob.id
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"Alice": ""}
    )
    assert entry.options["name_accounts"][binding.registry_id]["Alice"] is None
    assert manager.name_accounts.resolve(
        binding.registry_id, "Alice", await manager.name_accounts.users()
    ) == (None, "unassigned")
    assert alice.id != bob.id


async def test_cancel_does_not_save_automatic_suggestions(hass, provider, configured):
    entry, _ = configured
    await user(hass, "Alice")
    named_entity(hass, provider, "Alice")
    before = dict(entry.options)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    hass.config_entries.options.async_abort(result["flow_id"])
    assert dict(entry.options) == before


async def test_account_deactivated_while_editor_open_is_rejected(
    hass, provider, configured
):
    entry, _ = configured
    alice = await user(hass, "Alice")
    named_entity(hass, provider, "Alice")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    alice.is_active = False
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"Alice": alice.id}
    )
    assert result["errors"] == {"base": "invalid_account"}
    assert "name_accounts" not in entry.options


async def test_stale_form_cannot_overwrite_changed_names(hass, provider, configured):
    entry, _ = configured
    alice = await user(hass, "Alice")
    entity = named_entity(hass, provider, "Alice")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    hass.states.async_set(entity.entity_id, "Changed name")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"Alice": alice.id}
    )
    assert result["errors"] == {"base": "names_changed"}
    assert "Changed name" in suggest(result)
    assert "name_accounts" not in entry.options


async def test_ha_caller_wins_over_a_conflicting_name_match(hass, provider, configured):
    entry, manager = configured
    _, lock, log = provider
    alice = await user(hass, "Alice")
    bob = await user(hass, "Bob")
    binding = next(iter(manager.bindings.values()))
    hass.config_entries.async_update_entry(
        entry, options={"name_accounts": {binding.registry_id: {"Alice": bob.id}}}
    )
    await observe(hass, lock, context="real-call", user=alice.id)
    await publish(
        hass,
        log,
        command_context_id="real-call",
        command_user_id=alice.id,
        credential_name="Bob",
    )
    state = combined(hass)
    assert state.state == "Alice (via Home Assistant)"
    assert state.context.user_id == alice.id
    assert state.attributes["command_user_id"] == alice.id
    assert state.attributes["account_match"] == "home_assistant"


async def test_keypad_uses_connector_mapping_and_ignores_provider_account_assignment(
    hass, provider, configured
):
    entry, manager = configured
    _, _, log = provider
    alice = await user(hass, "Alice")
    bob = await user(hass, "Bob")
    await keypad(hass, log, "Alice", source_user=bob.id)
    state = combined(hass)
    assert state.context.user_id == alice.id
    assert state.attributes["account_match"] == "automatic"
    assert state.attributes["command_user_id"] is None
    binding = next(iter(manager.bindings.values()))
    hass.config_entries.async_update_entry(
        entry, options={"name_accounts": {binding.registry_id: {"Alice": bob.id}}}
    )
    await keypad(hass, log, "Alice", 8)
    state = combined(hass)
    assert state.context.user_id == bob.id
    assert state.attributes["account_match"] == "manual"
    assert state.state == "Alice (via Keypad)"


async def test_empty_names_and_missing_locks_return_clear_abort(hass, configured):
    entry, manager = configured
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == "abort" and result["reason"] == "no_names"
    await manager.stop()
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == "abort" and result["reason"] == "no_locks"


async def test_lock_disappearing_during_edit_cannot_save(hass, provider, configured):
    entry, _ = configured
    account = await user(hass, "Alice")
    named_entity(hass, provider, "Alice")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    _, lock, _ = provider
    er.async_get(hass).async_update_entity(
        lock.entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"Alice": account.id}
    )
    assert result["type"] == "abort" and result["reason"] == "lock_unavailable"
    assert "name_accounts" not in entry.options


async def test_manual_matches_survive_connector_reload_and_lock_entity_rename(
    hass, provider, configured
):
    entry, manager = configured
    bob = await user(hass, "Bob")
    named_entity(hass, provider, "Alice")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {"Alice": bob.id}
    )
    binding = next(iter(manager.bindings.values()))
    registry_key = binding.registry_id
    er.async_get(hass).async_update_entity(
        binding.lock_id, new_entity_id="lock.renamed_front_door"
    )
    hass.states.async_remove(binding.lock_id)
    hass.states.async_set("lock.renamed_front_door", "locked")
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    manager = entry.runtime_data
    binding = next(iter(manager.bindings.values()))
    assert binding.registry_id == registry_key
    assert binding.lock_id == "lock.renamed_front_door"
    assert manager.name_accounts.resolve(
        registry_key, "Alice", await manager.name_accounts.users()
    ) == (bob.id, "manual")


async def test_multiple_locks_select_and_edit_only_the_chosen_lock(
    hass, provider, configured
):
    from homeassistant.helpers import device_registry as dr

    entry, manager = configured
    account = await user(hass, "Alice")
    named_entity(hass, provider, "Alice")
    provider_entry, _, _ = provider
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=provider_entry.entry_id,
        identifiers={("ttlock_ble", "second-device")},
    )
    registry = er.async_get(hass)
    back_lock = registry.async_get_or_create(
        "lock",
        "ttlock_ble",
        "back-lock",
        config_entry=provider_entry,
        device_id=device.id,
    )
    back_log = registry.async_get_or_create(
        "event",
        "ttlock_ble",
        "back-log",
        config_entry=provider_entry,
        device_id=device.id,
    )
    back_name = registry.async_get_or_create(
        "text",
        "ttlock_ble",
        "back-name",
        config_entry=provider_entry,
        device_id=device.id,
        translation_key="card_name",
    )
    hass.states.async_set(back_lock.entity_id, "locked")
    hass.states.async_set(
        back_log.entity_id,
        "ready",
        {"event_types": ["lock", "unlock", "unlock_failed"]},
    )
    hass.states.async_set(back_name.entity_id, "Alice")
    await hass.async_block_till_done()
    assert len(manager.bindings) == 2
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == "init"
    from homeassistant.data_entry_flow import InvalidData

    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {"lock": "missing-key"}
        )
    first_lock = provider[1]
    registry.async_update_entity(
        first_lock.entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"lock": first_lock.id}
    )
    assert result["step_id"] == "init"
    assert result["errors"] == {"base": "lock_unavailable"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"lock": back_lock.id}
    )
    assert result["step_id"] == "names"
    assert suggest(result) == {"Alice": account.id}
    await hass.config_entries.options.async_configure(result["flow_id"], {"Alice": ""})
    assert entry.options["name_accounts"] == {back_lock.id: {"Alice": None}}


async def test_matching_options_do_not_discard_a_pending_real_ha_command(
    hass, provider, configured
):
    entry, manager = configured
    alice = await user(hass, "Alice")
    bob = await user(hass, "Bob")
    named_entity(hass, provider, "Alice")
    _, lock, log = provider
    await observe(hass, lock, context="pending-real", user=alice.id)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {"Alice": bob.id}
    )
    assert (lock.entity_id, "lock.unlock", "pending-real") in manager.journal.commands
    await publish(
        hass, log, command_context_id="pending-real", command_user_id=alice.id
    )
    assert combined(hass).context.user_id == alice.id
    assert combined(hass).state == "Alice (via Home Assistant)"
