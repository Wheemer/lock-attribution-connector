"""Name-only Matter Hub credential access. PIN hashes are never requested."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import quote

from aiohttp import ClientTimeout
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

DEFAULT_URL = "http://127.0.0.1:8482"
DISABLE_ENV = "LOCK_ATTRIBUTION_DISABLE_MATTERHUB"


@dataclass(frozen=True)
class MatterSlot:
    """Sanitized Matter Hub credential metadata for one lock slot."""

    entity_id: str
    slot: int
    name: str
    updated_at: int


class MatterHub(Protocol):
    async def slots_for(self, entity_id: str) -> list[MatterSlot] | None: ...

    async def rename(
        self, entity_id: str, slot: int, name: str, updated_at: int
    ) -> MatterSlot: ...


class MatterHubError(Exception):
    """A Matter Hub name write failed without exposing credential secrets."""


def parse_slots(payload: Any, entity_id: str) -> list[MatterSlot]:
    """Keep only sanitized slot metadata for the exact lock entity."""
    credentials = payload.get("credentials") if isinstance(payload, dict) else None
    if not isinstance(credentials, list):
        raise MatterHubError("Matter Hub returned an unexpected credential list")
    slots: list[MatterSlot] = []
    for item in credentials:
        if not isinstance(item, dict) or item.get("entityId") != entity_id:
            continue
        slot = item.get("slot")
        updated = item.get("updatedAt")
        name = item.get("name")
        if (
            isinstance(slot, int)
            and not isinstance(slot, bool)
            and 1 <= slot <= 10
            and isinstance(updated, int)
            and not isinstance(updated, bool)
            and updated >= 0
        ):
            slots.append(
                MatterSlot(
                    entity_id,
                    slot,
                    name.strip() if isinstance(name, str) else "",
                    updated,
                )
            )
    return sorted(slots, key=lambda item: item.slot)


class NullMatterHub:
    """Used when Matter Hub access is disabled for isolated tests."""

    async def slots_for(self, entity_id: str) -> list[MatterSlot] | None:
        return None

    async def rename(
        self, entity_id: str, slot: int, name: str, updated_at: int
    ) -> MatterSlot:
        raise MatterHubError("Matter Hub is unavailable")


class MatterHubClient:
    """Talk to the local Matter Hub name API without reading PIN material."""

    def __init__(self, hass: HomeAssistant, base_url: str = DEFAULT_URL) -> None:
        self.hass = hass
        self.base_url = base_url.rstrip("/")

    async def slots_for(self, entity_id: str) -> list[MatterSlot] | None:
        try:
            payload = await self._request("GET", "/api/lock-credentials/")
        except MatterHubError:
            return None
        try:
            return parse_slots(payload, entity_id)
        except MatterHubError:
            return None

    async def rename(
        self, entity_id: str, slot: int, name: str, updated_at: int
    ) -> MatterSlot:
        path = f"/api/lock-credentials/{quote(entity_id, safe='')}/name?slot={slot}"
        payload = await self._request(
            "PATCH", path, json={"name": name, "updatedAt": updated_at}
        )
        slots = parse_slots({"credentials": [payload]}, entity_id)
        if len(slots) != 1 or slots[0].slot != slot:
            raise MatterHubError("Matter Hub did not confirm the renamed slot")
        return slots[0]

    async def _request(
        self, method: str, path: str, json: dict[str, Any] | None = None
    ) -> Any:
        session = async_get_clientsession(self.hass)
        try:
            async with session.request(
                method,
                f"{self.base_url}{path}",
                json=json,
                timeout=ClientTimeout(total=2),
            ) as response:
                if response.status >= 400:
                    raise MatterHubError("Matter Hub rejected the name request")
                return await response.json(content_type=None)
        except MatterHubError:
            raise
        except Exception as err:
            raise MatterHubError("Matter Hub is unavailable") from err


def default_matterhub(hass: HomeAssistant) -> MatterHub:
    if os.environ.get(DISABLE_ENV) == "1":
        return NullMatterHub()
    return MatterHubClient(hass)
