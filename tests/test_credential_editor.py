"""Connector name fields write back to the exact BLE credential, never by guesswork."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.lock_attribution.const import DOMAIN
from custom_components.lock_attribution.matterhub import (
    MatterHubError,
    MatterSlot,
    parse_slots,
)
from tests.test_name_accounts import keypad, named_entity, user


@dataclass
class FakeMatterHub:
    slots: dict[str, list[MatterSlot]] = field(default_factory=dict)
    renames: list[tuple[str, int, str, int]] = field(default_factory=list)
    fail_rename: bool = False

    async def slots_for(self, entity_id: str) -> list[MatterSlot] | None:
        return list(self.slots.get(entity_id, []))

    async def rename(
        self, entity_id: str, slot: int, name: str, updated_at: int
    ) -> MatterSlot:
        self.renames.append((entity_id, slot, name, updated_at))
        if self.fail_rename:
            raise MatterHubError("stale")
        current = next(item for item in self.slots[entity_id] if item.slot == slot)
        if current.updated_at != updated_at:
            raise MatterHubError("stale")
        updated = MatterSlot(entity_id, slot, name, updated_at + 1)
        self.slots[entity_id] = [
            updated if item.slot == slot else item for item in self.slots[entity_id]
        ]
        return updated


async def register_ble_names(hass):
    calls = []

    async def set_value(call):
        entity_id = call.data["entity_id"]
        registry_entry = er.async_get(hass).async_get(entity_id)
        if registry_entry and registry_entry.platform == DOMAIN:
            component = hass.data["entity_components"]["text"]
            entity = component.get_entity(entity_id)
            await entity.async_set_value(call.data["value"])
            return
        calls.append(dict(call.data))
        hass.states.async_set(entity_id, call.data["value"])

    hass.services.async_register("text", "set_value", set_value)
    return calls


def name_field(hass, source_entity_id):
    return next(
        s
        for s in hass.states.async_all("text")
        if s.entity_id.startswith("text.")
        and s.attributes.get("source_entity_id") == source_entity_id
    )


async def link_slot(manager, source, slot):
    """Exercise exact-link plumbing without restoring removed UI controls."""
    binding = next(iter(manager.bindings.values()))
    credential = manager.credential(binding, source.id)
    await manager.link_matter_slot(binding, credential, slot)
    await manager.hass.async_block_till_done()


def account_field(hass, name):
    return next(
        s
        for s in hass.states.async_all("select")
        if s.attributes.get("reported_name") == name and "account_match" in s.attributes
    )


async def set_name(hass, entity_id, value):
    await hass.services.async_call(
        "text",
        "set_value",
        {"entity_id": entity_id, "value": value},
        blocking=True,
    )
    await hass.async_block_till_done()


async def choose(hass, entity_id, option):
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id, "option": option},
        blocking=True,
    )
    await hass.async_block_till_done()


@pytest.fixture
async def editor(hass, provider):
    alice = await user(hass, "Alice")
    source = named_entity(hass, provider, "Alice")
    card = named_entity(hass, provider, "Wallet", "card", translation_key="card_name")
    fingerprint = named_entity(
        hass, provider, "Thumb", "finger", translation_key="fingerprint_name"
    )
    hass.states.async_set("text.unrelated_code", "1234")
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    calls = await register_ble_names(hass)
    fake = FakeMatterHub(
        {
            provider[1].entity_id: [
                MatterSlot(provider[1].entity_id, 1, "Alice", 10),
                MatterSlot(provider[1].entity_id, 2, "Guest", 11),
            ]
        }
    )
    entry.runtime_data.matterhub = fake
    entry.runtime_data.notify()
    await hass.async_block_till_done()
    yield entry, entry.runtime_data, source, card, fingerprint, fake, calls, alice
    await hass.config_entries.async_unload(entry.entry_id)


async def test_typed_custom_name_writes_exact_ble_entity_and_keeps_secrets(
    hass, editor
):
    _, _, source, card, fingerprint, fake, calls, _ = editor
    field = name_field(hass, source.entity_id)
    await set_name(hass, field.entity_id, "Casey")
    assert calls == [{"entity_id": source.entity_id, "value": "Casey"}]
    assert hass.states.get(source.entity_id).state == "Casey"
    assert hass.states.get(card.entity_id).state == "Wallet"
    assert hass.states.get(fingerprint.entity_id).state == "Thumb"
    assert hass.states.get("text.unrelated_code").state == "1234"
    assert hass.states.get(field.entity_id).state == "Casey"
    assert fake.renames == []
    assert not any(
        "matter_slot" in s.attributes for s in hass.states.async_all("select")
    )


async def test_matching_matter_hub_names_never_create_a_slot_link(hass, editor):
    _, manager, source, _, _, fake, _, _ = editor
    field = name_field(hass, source.entity_id)
    await set_name(hass, field.entity_id, "Alice")
    assert fake.renames == []
    binding = next(iter(manager.bindings.values()))
    assert manager.name_accounts.slot_mapping(binding.registry_id) == {}


async def test_explicit_slot_link_then_rename_updates_only_that_slot(hass, editor):
    entry, manager, source, _, _, fake, _, _ = editor
    await link_slot(manager, source, 2)
    binding = next(iter(manager.bindings.values()))
    credential = manager.credential(binding, source.id)
    assert (
        entry.options["matter_slots"][binding.registry_id][credential.registry_id] == 2
    )
    lock_id = next(iter(manager.bindings))
    assert fake.renames == [(lock_id, 2, "Alice", 11)]
    field = name_field(hass, source.entity_id)
    await set_name(hass, field.entity_id, "Casey")
    assert fake.renames[-1] == (lock_id, 2, "Casey", 12)
    assert fake.slots[lock_id][0].name == "Alice"
    assert fake.slots[lock_id][1].name == "Casey"


async def test_rename_migrates_manual_account_match(hass, editor):
    entry, manager, source, _, _, _, _, alice = editor
    bob = await user(hass, "Bob")
    account = account_field(hass, "Alice")
    await choose(hass, account.entity_id, "Bob")
    field = name_field(hass, source.entity_id)
    await set_name(hass, field.entity_id, "Casey")
    await hass.async_block_till_done()
    binding = next(iter(manager.bindings.values()))
    assert entry.options["name_accounts"][binding.registry_id] == {"Casey": bob.id}
    renamed = account_field(hass, "Casey")
    assert renamed.entity_id == account.entity_id
    assert renamed.state == "Bob"
    log = type("Log", (), {"entity_id": next(iter(manager.bindings.values())).event_id})
    await keypad(hass, log, "Casey")
    sensor = next(
        s for s in hass.states.async_all("sensor") if "last_unlocked" in s.entity_id
    )
    assert sensor.state == "Casey (via Keypad)"
    assert sensor.context.user_id == bob.id
    assert alice.id != bob.id


async def test_unnamed_credential_can_be_named_from_the_connector(hass, provider):
    await register_ble_names(hass)
    source = named_entity(hass, provider, "")
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await register_ble_names(hass)
    field = name_field(hass, source.entity_id)
    assert field.state == ""
    await set_name(hass, field.entity_id, "Casey")
    assert hass.states.get(source.entity_id).state == "Casey"
    assert account_field(hass, "Casey").state == "Unassigned"
    await hass.config_entries.async_unload(entry.entry_id)


async def test_invalid_name_does_not_write_ble_or_matter_hub(hass, editor):
    _, _, source, _, _, fake, calls, _ = editor
    field = name_field(hass, source.entity_id)
    with pytest.raises(ServiceValidationError):
        await set_name(hass, field.entity_id, "x" * 65)
    assert calls == []
    assert hass.states.get(source.entity_id).state == "Alice"
    assert fake.renames == []


async def test_linked_rename_fails_closed_when_matter_hub_rejects(hass, editor):
    _, manager, source, _, _, fake, _, _ = editor
    await link_slot(manager, source, 1)
    fake.fail_rename = True
    field = name_field(hass, source.entity_id)
    with pytest.raises(ServiceValidationError):
        await set_name(hass, field.entity_id, "Casey")
    assert hass.states.get(source.entity_id).state == "Casey"


async def test_slot_cannot_be_linked_to_two_credentials(hass, editor):
    _, manager, source, card, _, _, _, _ = editor
    await link_slot(manager, source, 1)
    with pytest.raises(ValueError):
        await link_slot(manager, card, 1)
    binding = next(iter(manager.bindings.values()))
    assert manager.name_accounts.linked_slot(binding.registry_id, card.id) is None
    assert hass.states.get(source.entity_id).state == "Alice"
    assert hass.states.get(card.entity_id).state == "Wallet"


def test_parse_slots_ignores_other_locks_and_secret_fields():
    slots = parse_slots(
        {
            "credentials": [
                {
                    "entityId": "lock.front",
                    "slot": 1,
                    "name": "Alice",
                    "updatedAt": 4,
                    "hasPinCode": True,
                    "pinCodeHash": "secret",
                },
                {
                    "entityId": "lock.back",
                    "slot": 1,
                    "name": "Alice",
                    "updatedAt": 5,
                },
            ]
        },
        "lock.front",
    )
    assert slots == [MatterSlot("lock.front", 1, "Alice", 4)]
    assert not hasattr(slots[0], "pinCodeHash")


async def test_name_and_account_controls_stay_on_the_connector_device(hass, editor):
    entry, _, source, _, _, _, _, _ = editor
    registry = er.async_get(hass)
    field = registry.async_get(name_field(hass, source.entity_id).entity_id)
    account = registry.async_get(account_field(hass, "Alice").entity_id)
    assert field.config_entry_id == entry.entry_id
    assert account.device_id == field.device_id
