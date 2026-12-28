"""A prepopulated editable name/account list for each discovered lock."""

from __future__ import annotations

from typing import Any

import probatio as vol
from homeassistant.config_entries import ConfigFlowResult, OptionsFlow
from homeassistant.helpers import selector

from .models import Binding
from .name_accounts import CONF_NAME_ACCOUNTS


class NameAccountsOptionsFlow(OptionsFlow):
    """Edit account matches without reloading or discarding pending operations."""

    _lock_key: str
    _shown_names: tuple[str, ...] = ()
    _snapshot: dict[str, str | None] | None = None

    def _bindings(self) -> dict[str, Binding]:
        manager = self.config_entry.runtime_data
        return {b.registry_id: b for b in manager.bindings.values()}

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        bindings = self._bindings()
        if not bindings:
            return self.async_abort(reason="no_locks")
        if user_input is None and len(bindings) == 1:
            self._lock_key = next(iter(bindings))
            return await self.async_step_names()
        errors = {}
        if user_input:
            if user_input.get("lock") in bindings:
                self._lock_key = user_input["lock"]
                return await self.async_step_names()
            errors["base"] = "lock_unavailable"
        options: list[selector.SelectOptionDict] = []
        for key, binding in bindings.items():
            state = self.hass.states.get(binding.lock_id)
            options.append(
                {"value": key, "label": state.name if state else binding.lock_id}
            )
        return self.async_show_form(
            step_id="init",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required("lock"): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options, mode=selector.SelectSelectorMode.DROPDOWN
                        )
                    )
                }
            ),
        )

    async def async_step_names(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        manager = self.config_entry.runtime_data
        binding = self._bindings().get(self._lock_key)
        if binding is None:
            return self.async_abort(reason="lock_unavailable")
        names = tuple(sorted(manager.names_for(binding), key=str.casefold))
        if not names:
            return self.async_abort(reason="no_names")
        users = await manager.name_accounts.users()
        current = manager.name_accounts.mapping(self._lock_key)
        errors = {}
        if user_input is not None:
            if names != self._shown_names or current != self._snapshot:
                errors["base"] = "names_changed"
            elif any(value and value not in users for value in user_input.values()):
                errors["base"] = "invalid_account"
            else:
                all_mappings = self.config_entry.options.get(CONF_NAME_ACCOUNTS, {})
                all_mappings = (
                    dict(all_mappings) if isinstance(all_mappings, dict) else {}
                )
                all_mappings[self._lock_key] = {
                    name: user_input.get(name) or None for name in names
                }
                return self.async_create_entry(
                    title="",
                    data={
                        **self.config_entry.options,
                        CONF_NAME_ACCOUNTS: all_mappings,
                    },
                )
        account_options: list[selector.SelectOptionDict] = [
            {"value": "", "label": "Unassigned"}
        ]
        labels = [user.name for user in users.values()]
        for user in sorted(users.values(), key=lambda u: (u.name or u.id).casefold()):
            label = user.name or user.id
            if labels.count(user.name) > 1:
                label = f"{label} ({user.id})"
            account_options.append({"value": user.id, "label": label})
        fields = {}
        suggestions = {}
        for name in names:
            fields[vol.Optional(name)] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=account_options, mode=selector.SelectSelectorMode.DROPDOWN
                )
            )
            account, _ = manager.name_accounts.resolve(self._lock_key, name, users)
            suggestions[name] = account or ""
        self._shown_names = names
        self._snapshot = current
        schema = self.add_suggested_values_to_schema(vol.Schema(fields), suggestions)
        state = self.hass.states.get(binding.lock_id)
        return self.async_show_form(
            step_id="names",
            errors=errors,
            data_schema=schema,
            description_placeholders={"lock": state.name if state else binding.lock_id},
        )
