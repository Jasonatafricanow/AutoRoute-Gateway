"""StateStore protocol: what the routing layer needs from the state layer.

Production implementation is SQLite (gateway/state/sqlite.py); tests use
SqliteStateStore(":memory:"). All observations bind to a StateSubject scope (§9).
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from ..domain.state import (
    CredentialState,
    HealthState,
    QuotaState,
    StateSubject,
)


class StateStore(Protocol):
    """Runtime state (gateway.db). Never configuration, never secrets."""

    # --- health ---
    def get_health(self, subject: StateSubject) -> HealthState: ...
    def set_health(
        self, subject: StateSubject, state: HealthState, reason: str = "", cooldown_until: datetime | None = None
    ) -> None: ...

    # --- quota ---
    def get_quota(self, subject: StateSubject) -> QuotaState: ...
    def set_quota(
        self, subject: StateSubject, state: QuotaState, reason: str = "", cooldown_until: datetime | None = None
    ) -> None: ...

    # --- credential ---
    def get_credential(self, subject: StateSubject) -> CredentialState: ...
    def set_credential(self, subject: StateSubject, state: CredentialState, reason: str = "") -> None: ...

    # --- cooldown (max across health/quota for the subject) ---
    def get_cooldown(self, subject: StateSubject) -> datetime | None: ...

    # --- route events (observability §15) ---
    def record_route_event(self, event: dict) -> None: ...

    # --- health/status endpoints ---
    def snapshot(self) -> dict: ...
