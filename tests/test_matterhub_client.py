"""Matter Hub client uses the name-only API and never consumes PIN material."""

from __future__ import annotations

import os
from typing import Any
from unittest.mock import patch

import pytest

from custom_components.lock_attribution.matterhub import (
    MatterHubClient,
    MatterHubError,
    MatterSlot,
    NullMatterHub,
    default_matterhub,
    parse_slots,
)


class FakeResponse:
    def __init__(self, status: int, payload: Any):
        self.status = status
        self._payload = payload

    async def json(self, content_type: None = None) -> Any:
        return self._payload

    async def __aenter__(self) -> FakeResponse:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None


class FakeSession:
    def __init__(self, responses: list[FakeResponse | Exception]):
        self.responses = responses
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def request(
        self,
        method: str,
        url: str,
        json: dict[str, Any] | None = None,
        timeout: object = None,
    ) -> FakeResponse:
        self.calls.append((method, url, json))
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


async def test_null_client_and_default_disable(hass, monkeypatch):
    monkeypatch.setenv("LOCK_ATTRIBUTION_DISABLE_MATTERHUB", "1")
    client = default_matterhub(hass)
    assert isinstance(client, NullMatterHub)
    assert await client.slots_for("lock.front") is None
    with pytest.raises(MatterHubError):
        await client.rename("lock.front", 1, "Casey", 1)


async def test_http_client_lists_and_renames_name_only(hass):
    session = FakeSession(
        [
            FakeResponse(
                200,
                {
                    "credentials": [
                        {
                            "entityId": "lock.front",
                            "slot": 2,
                            "name": "Guest",
                            "updatedAt": 9,
                            "hasPinCode": True,
                            "pinCodeHash": "must-not-be-read",
                        }
                    ]
                },
            ),
            FakeResponse(
                200,
                {
                    "entityId": "lock.front",
                    "slot": 2,
                    "name": "Casey",
                    "updatedAt": 10,
                    "hasPinCode": True,
                },
            ),
        ]
    )
    client = MatterHubClient(hass, "http://matterhub.test")
    with patch(
        "custom_components.lock_attribution.matterhub.async_get_clientsession",
        return_value=session,
    ):
        slots = await client.slots_for("lock.front")
        renamed = await client.rename("lock.front", 2, "Casey", 9)
    assert slots == [MatterSlot("lock.front", 2, "Guest", 9)]
    assert renamed == MatterSlot("lock.front", 2, "Casey", 10)
    assert session.calls == [
        ("GET", "http://matterhub.test/api/lock-credentials/", None),
        (
            "PATCH",
            "http://matterhub.test/api/lock-credentials/lock.front/name?slot=2",
            {"name": "Casey", "updatedAt": 9},
        ),
    ]
    assert "pin" not in str(session.calls).casefold()


async def test_http_client_fails_closed_on_errors(hass):
    session = FakeSession(
        [
            FakeResponse(200, {"nope": True}),
            FakeResponse(409, {"error": "stale"}),
            OSError("offline"),
        ]
    )
    client = MatterHubClient(hass, "http://matterhub.test")
    with patch(
        "custom_components.lock_attribution.matterhub.async_get_clientsession",
        return_value=session,
    ):
        assert await client.slots_for("lock.front") is None
        with pytest.raises(MatterHubError):
            await client.rename("lock.front", 1, "Casey", 1)
        assert await client.slots_for("lock.front") is None


def test_parse_slots_rejects_malformed_payloads():
    with pytest.raises(MatterHubError):
        parse_slots(["not-a-dict"], "lock.front")
    assert (
        parse_slots({"credentials": [{"entityId": "lock.front"}]}, "lock.front") == []
    )


def test_default_client_without_disable(hass, monkeypatch):
    monkeypatch.delenv("LOCK_ATTRIBUTION_DISABLE_MATTERHUB", raising=False)
    assert isinstance(default_matterhub(hass), MatterHubClient)
    os.environ["LOCK_ATTRIBUTION_DISABLE_MATTERHUB"] = "1"
