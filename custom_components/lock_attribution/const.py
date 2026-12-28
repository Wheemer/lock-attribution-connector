"""Protocol and bounded in-memory journal limits."""

from __future__ import annotations

DOMAIN = "lock_attribution"
VERSION = 1
RETENTION_SECONDS = 120
MAX_OPERATIONS = 256
MAX_RECORDS = 512
ACTIONS = frozenset({"lock.lock", "lock.unlock", "lock.open"})
EVENT_OPERATION = "lock_attribution_operation"
EVENT_UPDATED = "lock_attribution_updated"
