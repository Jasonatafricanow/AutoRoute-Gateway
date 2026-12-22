# AutoRoute-Gateway Agent Instructions

Concise engineering contract for code-changing agents working in `AutoRoute-Gateway`. See `ARCHITECTURE.md` for the module map.

## Core Invariants & SSOT
- **Routing order**: Capability filtering (`gateway/routing/capability_gate.py`) always runs before scoring (`gateway/routing/scorer.py`).
- **Commit boundary**: Never fall back across providers after the first substantive stream chunk is committed (`gateway/service.py`).
- **Credential scope**: Health and quota state (`gateway/state/sqlite.py`) stays credential-scoped; one failed key must not disable sibling keys.
- **Host scripts**: Do NOT delete or alter `restart-model-gateway*.bat` without an explicit host scheduler audit.

## Untrusted Boundaries
- Parse, validate, and narrow once at ingress/egress boundaries:
  - HTTP ingress & auth (`gateway/app.py`, `gateway/api/`): enforce loopback + `Origin`/foreign-`Host` rejection when `server.auth.token` is unset; use constant-time token comparison.
  - Capture proxy (`gateway/capture/`, `tools/capture_proxy.py`), upstream LLM responses (`gateway/providers/`, `gateway/executors/codex.py`), config/env loading (`gateway/config/`), and SQLite state (`gateway/state/`).
- Keep `gateway/domain/`, `gateway/routing/`, and `gateway/policy/` free of bare `except Exception` swallows or defensive `getattr`/`isinstance` armor.

## Testing Law
- Use native `pytest.raises(...)` for error assertions; never invent custom exception-catching wrappers.
- Prefer boundary fakes (`tests/fakes.py`) and HTTP/service contracts over patching private `_methods` or internal attributes.
- Never weaken assertions or add test-only auth/host bypasses in production code.

## Static Ratchets & Net LOC
- `scripts/check_ruff_baseline.py` enforces `E, F, I, UP, B, BLE001, C901` across `gateway/` and `tests/`, plus `SLF001` on `gateway/`, against `scripts/ruff-baseline.json`.
- Never add `BLE001`, `C901`, or `SLF001` to global Ruff `ignore`; existing debt may only shrink monotonically.
- Review Net LOC on bugfixes and refactors (prefer shrinking or neutral diffs); avoid speculative abstraction layers.
