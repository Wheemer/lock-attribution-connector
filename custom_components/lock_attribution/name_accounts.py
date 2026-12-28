"""Editable, lock-scoped name matches; never a replacement for HA caller context."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from homeassistant.auth.models import User
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

CONF_NAME_ACCOUNTS = "name_accounts"
CONF_MATTER_SLOTS = "matter_slots"
MAX_SEEN_NAMES = 256
MAX_CREDENTIAL_NAME = 64


def clean_name(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if value and len(value) <= 256 and value.isprintable() else None


def clean_credential_name(value: Any, *, allow_empty: bool = False) -> str | None:
    """TTLock BLE name entities accept at most 64 printable characters."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value:
        return "" if allow_empty else None
    if len(value) > MAX_CREDENTIAL_NAME or not value.isprintable():
        return None
    return value


class NameAccounts:
    """Keep editable overrides in this connector's config entry, keyed by lock/name."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry[Any] | None = None):
        self.hass = hass
        self.entry = entry
        self.seen: dict[str, dict[str, None]] = {}

    def remember(self, lock_key: str, name: str) -> None:
        normalized = clean_name(name)
        if normalized is None:
            return
        name = normalized
        names = self.seen.setdefault(lock_key, {})
        names[name] = None
        while len(names) > MAX_SEEN_NAMES:
            names.pop(next(iter(names)))

    def mapping(self, lock_key: str) -> dict[str, str | None]:
        all_mappings = (
            self.entry.options.get(CONF_NAME_ACCOUNTS, {}) if self.entry else {}
        )
        if not isinstance(all_mappings, dict):
            return {}
        values = all_mappings.get(lock_key, {})
        if not isinstance(values, dict):
            return {}
        return {
            name: value
            for name, value in values.items()
            if clean_name(name) == name and (value is None or isinstance(value, str))
        }

    def set_override(
        self, lock_key: str, name: str, account: str | None, *, automatic: bool = False
    ) -> None:
        if self.entry is None or clean_name(name) != name:
            raise ValueError(
                "A configured connector and valid reported name are required"
            )
        existing = self.entry.options.get(CONF_NAME_ACCOUNTS, {})
        mappings = dict(existing) if isinstance(existing, dict) else {}
        values = self.mapping(lock_key)
        if automatic:
            values.pop(name, None)
        else:
            values[name] = account
        if values:
            mappings[lock_key] = values
        else:
            mappings.pop(lock_key, None)
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, CONF_NAME_ACCOUNTS: mappings}
        )

    def rename(self, lock_key: str, old: str, new: str) -> None:
        """Move a saved account match when the reported credential name changes."""
        old_name = clean_name(old)
        new_name = clean_name(new)
        if old_name is None:
            return
        seen = self.seen.get(lock_key)
        if seen and old_name in seen:
            seen.pop(old_name)
            if new_name:
                seen[new_name] = None
        if self.entry is None:
            return
        values = self.mapping(lock_key)
        if old_name not in values:
            return
        account = values.pop(old_name)
        if new_name and new_name not in values:
            values[new_name] = account
        existing = self.entry.options.get(CONF_NAME_ACCOUNTS, {})
        mappings = dict(existing) if isinstance(existing, dict) else {}
        if values:
            mappings[lock_key] = values
        else:
            mappings.pop(lock_key, None)
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, CONF_NAME_ACCOUNTS: mappings}
        )

    def slot_mapping(self, lock_key: str) -> dict[str, int]:
        stored = self.entry.options.get(CONF_MATTER_SLOTS, {}) if self.entry else {}
        if not isinstance(stored, dict):
            return {}
        values = stored.get(lock_key, {})
        if not isinstance(values, dict):
            return {}
        return {
            key: slot
            for key, slot in values.items()
            if isinstance(key, str)
            and isinstance(slot, int)
            and not isinstance(slot, bool)
            and 1 <= slot <= 10
        }

    def linked_slot(self, lock_key: str, credential_id: str) -> int | None:
        return self.slot_mapping(lock_key).get(credential_id)

    def set_slot(self, lock_key: str, credential_id: str, slot: int | None) -> None:
        if self.entry is None or not credential_id:
            raise ValueError(
                "A configured connector and credential identity are required"
            )
        if slot is not None and (
            not isinstance(slot, int) or isinstance(slot, bool) or not 1 <= slot <= 10
        ):
            raise ValueError("Matter Hub slots are numbered 1 to 10")
        existing = self.entry.options.get(CONF_MATTER_SLOTS, {})
        mappings = dict(existing) if isinstance(existing, dict) else {}
        values = self.slot_mapping(lock_key)
        if slot is None:
            values.pop(credential_id, None)
        else:
            taken = [
                other
                for other, linked in values.items()
                if linked == slot and other != credential_id
            ]
            if taken:
                raise ValueError("That Matter Hub slot is already linked")
            values[credential_id] = slot
        if values:
            mappings[lock_key] = values
        else:
            mappings.pop(lock_key, None)
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, CONF_MATTER_SLOTS: mappings}
        )

    async def users(self) -> dict[str, User]:
        return {
            u.id: u
            for u in await self.hass.auth.async_get_users()
            if u.is_active and not u.system_generated
        }

    def resolve(
        self, lock_key: str, name: str, users: dict[str, User]
    ) -> tuple[str | None, str | None]:
        normalized = clean_name(name)
        if normalized is None:
            return None, None
        name = normalized
        overrides = self.mapping(lock_key)
        if name in overrides:
            account = overrides[name]
            return (account, "manual") if account in users else (None, "unassigned")
        matches = [
            u.id
            for u in users.values()
            if u.name and u.name.strip().casefold() == name.casefold()
        ]
        return (matches[0], "automatic") if len(matches) == 1 else (None, None)
