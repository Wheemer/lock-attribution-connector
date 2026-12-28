"""Version 1 source-only protocol on the existing authenticated HA socket."""

from __future__ import annotations

from typing import Any

import probatio as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .const import ACTIONS, DOMAIN, VERSION


def can_control(connection: websocket_api.ActiveConnection, entity_id: str) -> bool:
    return connection.user.is_active and connection.user.permissions.check_entity(
        entity_id, POLICY_CONTROL
    )


@websocket_api.websocket_command(
    {"type": "lock_attribution/capabilities", "version": VERSION}
)
@callback
def capabilities(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    manager = hass.data.get(DOMAIN)
    entities = (
        sorted(entity for entity in manager.bindings if can_control(connection, entity))
        if manager
        else []
    )
    connection.send_result(msg["id"], {"version": VERSION, "entities": entities})


@websocket_api.websocket_command(
    {
        "type": "lock_attribution/report",
        "version": VERSION,
        vol.Required("entity_id"): str,
        vol.Required("action"): vol.In(ACTIONS),
        vol.Required("context_id"): vol.All(str, vol.Length(min=1, max=128)),
        vol.Required("source"): vol.All(str, vol.Length(min=1, max=128)),
    }
)
@callback
def report(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    manager = hass.data.get(DOMAIN)
    result = {"accepted": False}
    if manager and can_control(connection, msg["entity_id"]):
        result = manager.report(
            msg["entity_id"],
            msg["action"],
            msg["context_id"],
            connection.user.id,
            msg["source"],
        )
    connection.send_result(msg["id"], result)


@callback
def register(hass: HomeAssistant) -> bool:
    handlers = hass.data.get(websocket_api.DOMAIN, {})
    names = {
        "lock_attribution/capabilities": capabilities,
        "lock_attribution/report": report,
    }
    # Never silently replace a different receiver claiming the same protocol.
    if any(
        name in handlers and handlers[name][0] is not handler
        for name, handler in names.items()
    ):
        return False
    for handler in names.values():
        websocket_api.async_register_command(hass, handler)
    return True
