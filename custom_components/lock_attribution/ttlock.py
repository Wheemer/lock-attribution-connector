"""Adapter for the public event schema exported by TTLock BLE #202/#203."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .models import Binding, Credential, Evidence

METHODS = {
    "passcode": "Keypad",
    "card": "Card",
    "fingerprint": "Fingerprint",
    "mechanical_key": "Manual",
    "key_fob": "Key fob",
    "wireless_keypad": "Wireless keypad",
    "gateway": "Gateway",
    "face": "Face",
    "palm_vein": "Palm vein",
    "qr_code": "QR code",
}
APP_ACTIONS = {
    "mobile_unlock": "lock.unlock",
    "operate_ble_lock": "lock.lock",
    "app_dead_lock": "lock.lock",
    "app_unlock_failed_lock_reverse": "lock.unlock",
}
NAME_KINDS = {
    "passcode_name": "passcode",
    "card_name": "card",
    "fingerprint_name": "fingerprint",
}


# These are confirmed keypad operations in TTLock BLE's public event schema.
# Physical records can legitimately lack the SDK's remote-acknowledgement ID.
KEYPAD_EVENTS = {
    "keyboard_password_unlock": "unlock",
    "admin_code_unlock": "unlock",
    "passcode_lock": "lock",
    "error_password_unlock": "unlock_failed",
    "passcode_unlock_failed_lock_reverse": "unlock_failed",
    "passcode_expired": "unlock_failed",
    "passcode_in_black_list": "unlock_failed",
}


def integer(value: Any) -> int | None:
    return (
        value
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0
        else None
    )


def decode(
    attributes: Mapping[str, Any], *, context_user_id: str | None = None
) -> Evidence | None:
    kind = attributes.get("event_type")
    record_type = attributes.get("record_type")
    raw_record_id = attributes.get("record_id")
    record_id = integer(raw_record_id)
    if (
        not isinstance(kind, str)
        or kind not in {"unlock", "lock", "unlock_failed"}
        or not isinstance(record_type, str)
        or (raw_record_id is not None and record_id is None)
    ):
        return None
    if record_id is None and not (
        KEYPAD_EVENTS.get(record_type) == kind
        and attributes.get("credential_type") == "passcode"
    ):
        return None
    if record_type in KEYPAD_EVENTS and KEYPAD_EVENTS[record_type] != kind:
        return None
    if record_type.startswith("double_check_"):
        return None
    action = APP_ACTIONS.get(
        record_type, "lock.lock" if kind == "lock" else "lock.unlock"
    )
    if record_type in APP_ACTIONS:
        expected = (
            "unlock_failed"
            if record_type == "app_unlock_failed_lock_reverse"
            else ("lock" if action == "lock.lock" else "unlock")
        )
        if kind != expected:
            return None
    uid = integer(attributes.get("uid"))
    context = attributes.get("command_context_id")
    user_id = attributes.get("command_user_id")
    app = record_type in APP_ACTIONS
    exact = (
        app
        and uid is not None
        and uid > 0
        and isinstance(context, str)
        and bool(context)
        and (user_id is None or (isinstance(user_id, str) and bool(user_id)))
    )
    person = attributes.get("credential_name") if not app else None
    credential_type = attributes.get("credential_type")
    method = (
        METHODS.get(credential_type, "Lock")
        if isinstance(credential_type, str)
        else "Lock"
    )
    return Evidence(
        action,
        record_id,
        uid,
        context if exact else None,
        user_id if exact else None,
        person.strip() if isinstance(person, str) and person.strip() else None,
        "Home Assistant" if exact else ("Bluetooth" if app else method),
        kind != "unlock_failed",
    )


def _slot_order(item: Credential) -> tuple[int, int, str]:
    """Match TTLock BLE: numeric card labels first, then passcode labels."""
    if item.label.isdigit():
        return (0, int(item.label), "")
    return (1, 0, item.label)


class TTLockProvider:
    """Public entity-registry and operation-event contract of #202/#203."""

    domain = "ttlock_ble"

    def decode(
        self, attributes: Mapping[str, Any], *, context_user_id: str | None = None
    ) -> Evidence | None:
        return decode(attributes, context_user_id=context_user_id)

    def credentials(self, hass: HomeAssistant, binding: Binding) -> list[Credential]:
        """Discover public name entities by registry identity, never by codes."""
        found: list[Credential] = []
        for entry in er.async_get(hass).entities.values():
            kind = NAME_KINDS.get(entry.translation_key or "")
            if (
                kind
                and entry.platform == self.domain
                and entry.domain == "text"
                and entry.config_entry_id == binding.entry_id
                and entry.device_id == binding.device_id
                and not entry.disabled
            ):
                state = hass.states.get(entry.entity_id)
                if not state or state.state in {STATE_UNKNOWN, STATE_UNAVAILABLE}:
                    continue
                source = state.name or entry.original_name or kind
                found.append(
                    Credential(
                        entry.id,
                        entry.entity_id,
                        entry.unique_id or "",
                        kind,
                        state.state,
                        source.rsplit(" ", 1)[-1],
                    )
                )
        found.sort(key=_slot_order)
        numbered: list[Credential] = []
        counts: dict[str, int] = {}
        for item in found:
            counts[item.kind] = counts.get(item.kind, 0) + 1
            kind_label = {
                "card": "Card slot",
                "passcode": "Passcode slot",
                "fingerprint": "Fingerprint slot",
            }.get(item.kind, "Slot")
            numbered.append(
                Credential(
                    item.registry_id,
                    item.entity_id,
                    item.unique_id,
                    item.kind,
                    item.name,
                    f"{kind_label} {counts[item.kind]}",
                )
            )
        return numbered

    def credential_names(self, hass: HomeAssistant, binding: Binding) -> set[str]:
        """Read public credential name entities, never codes or credential stores."""
        return {item.name for item in self.credentials(hass, binding) if item.name}

    def discover(self, hass: HomeAssistant) -> list[Binding]:
        groups: dict[tuple[str, str], list[er.RegistryEntry]] = {}
        for entry in er.async_get(hass).entities.values():
            if (
                entry.platform != self.domain
                or not entry.device_id
                or not entry.config_entry_id
                or entry.disabled
            ):
                continue
            config = hass.config_entries.async_get_entry(entry.config_entry_id)
            if not config or config.state is not ConfigEntryState.LOADED:
                continue
            if entry.domain in {"lock", "event"}:
                groups.setdefault((entry.config_entry_id, entry.device_id), []).append(
                    entry
                )
        bindings = []
        for (entry_id, device_id), entities in groups.items():
            locks = [entry for entry in entities if entry.domain == "lock"]
            events = [entry for entry in entities if entry.domain == "event"]
            if len(locks) != 1 or len(events) != 1:
                continue
            lock, event = locks[0], events[0]
            lock_state, event_state = (
                hass.states.get(lock.entity_id),
                hass.states.get(event.entity_id),
            )
            if (
                not lock_state
                or lock_state.state in {STATE_UNKNOWN, STATE_UNAVAILABLE}
                or not event_state
                or event_state.state == STATE_UNAVAILABLE
            ):
                continue
            if event_state.attributes.get("restored") or not {
                "lock",
                "unlock",
            }.issubset(event_state.attributes.get("event_types", [])):
                continue
            bindings.append(
                Binding(lock.entity_id, event.entity_id, lock.id, device_id, entry_id)
            )
        return bindings
