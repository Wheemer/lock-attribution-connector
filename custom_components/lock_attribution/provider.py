"""Minimal adapter boundary; the host does not inspect integration runtimes."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from homeassistant.core import HomeAssistant

from .models import Binding, Credential, Evidence


class Provider(Protocol):
    domain: str

    def discover(self, hass: HomeAssistant) -> list[Binding]: ...

    def credential_names(self, hass: HomeAssistant, binding: Binding) -> set[str]: ...

    def credentials(
        self, hass: HomeAssistant, binding: Binding
    ) -> list[Credential]: ...

    def decode(
        self, attributes: Mapping[str, Any], *, context_user_id: str | None = None
    ) -> Evidence | None: ...
