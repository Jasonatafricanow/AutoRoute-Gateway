# AutoRoute-Gateway architecture (one-page map)

A short map for someone about to change the code: how the `gateway` packages depend on each other, the
contracts clients rely on, and the mistakes already made once. Design rationale is in the
[README](README.md) ("Core boundaries") and [DEVELOPMENT.md](DEVELOPMENT.md).

Checked against `main` on 2026-12-05.

## 1. Core module dependencies

Runtime dependencies: FastAPI, uvicorn, httpx, pydantic, PyYAML ([`pyproject.toml`](pyproject.toml)).
Arrows mean "imports".

```mermaid
flowchart TB
  APP["app.py<br/>auth, loopback/Origin checks"] --> API["api/<br/>openai.py · status.py"]
  APP --> CFG & SVC & ST
  API --> SVC["service.py<br/>request pipeline"]
  SVC --> RT["routing/<br/>candidate_builder, capability_gate,<br/>scorer, fallback"]
  SVC --> POL["policy/<br/>error_classifier, retry_policy"]
  SVC --> PRV["providers/<br/>openai_compatible, gemini, registry"]
  SVC --> EXE["executors/codex.py<br/>(opt-in)"]
  RT --> POL & ST & CFG
  CFG["config/<br/>gateway.yaml schema + loader"] --> DOM
  ST["state/<br/>SQLite health / quota"] --> DOM
  PRV & EXE --> DOM["domain/<br/>provider, credential, model,<br/>capability, candidate, state"]
```

| Package | Owns |
|---|---|
| [`domain/`](gateway/domain) | Value types. Provider and credential are separate entities |
| [`config/`](gateway/config) | `gateway.yaml` schema: providers, credentials, virtual models, routes, auth |
| [`routing/`](gateway/routing) | Build provider × credential × model candidates, drop those lacking a required capability, score, order fallback |
| [`policy/`](gateway/policy) | Normalize upstream errors into `ErrorClass` (`auth`, `token_limit`, `rate_limit`, `quota`, `model_not_found`, `network`, `server`, `unknown`) and decide retry |
| [`providers/`](gateway/providers) | HTTP adapters per upstream protocol |
| [`executors/codex.py`](gateway/executors/codex.py) | Optional Codex CLI executor; disabled by default and not in the default route |
| [`state/`](gateway/state) | SQLite store for credential-scoped health and quota |
| [`service.py`](gateway/service.py) | The pipeline and the streaming commit boundary |

## 2. Interface contracts

| Route | Contract |
|---|---|
| `POST /v1/chat/completions` | OpenAI-compatible, streaming or not. `model` names a virtual model; the gateway picks the concrete upstream. |
| `GET /v1/models` | Virtual models clients may ask for |
| `GET /health`, `/ready`, `/providers`, `/routes` | Status and introspection |

- **Capability before scoring.** Streaming, tools, vision and context needs filter candidates before
  any preference applies.
- **Commit boundary.** Before the first substantive chunk reaches the client, a failure falls back to
  the next legal candidate. After it, the stream ends with a partial-stream failure; the gateway never
  splices two upstreams into one answer.
- **Credential-scoped health.** One exhausted or invalid key does not disable the other keys of the
  same provider.
- **Auth.** With `server.auth.token`, Bearer token (constant-time compare). Without it, loopback peers
  only, and requests carrying `Origin` or a non-loopback `Host` are refused. Behind a same-host reverse
  proxy every peer looks like loopback, so configure a token there.

## 3. Pitfalls already hit

| What went wrong | Fix | Guard now |
|---|---|---|
| A role-only first stream event closed the fallback window, so a failure right after it surfaced as a partial failure instead of falling back. | [#2](https://github.com/Jasonatafricanow/AutoRoute-Gateway/pull/2): metadata/role-only prefix events are buffered until real content. | [`tests/test_chat_stream_events.py`](tests/test_chat_stream_events.py), [`tests/test_fallback.py`](tests/test_fallback.py) |
| Nullable SQLite scope keys made provider-level health/quota upserts unstable (duplicate rows). | [#2](https://github.com/Jasonatafricanow/AutoRoute-Gateway/pull/2): keys normalized to non-NULL, legacy NULL rows deduplicated. | [`tests/test_state_sqlite.py`](tests/test_state_sqlite.py) |
| The Codex CLI executor was a default last resort and inherited the gateway's cwd and environment. Even `--sandbox read-only` can read the `.env` with upstream keys. | [#2](https://github.com/Jasonatafricanow/AutoRoute-Gateway/pull/2): opt-in only, isolated cwd, sanitized env; README warns to run it under a separate OS user. | [`tests/test_codex_executor.py`](tests/test_codex_executor.py) |
| Without a token, any web page in a local browser could call the gateway (cross-origin or DNS rebinding) and spend the upstream keys; a non-IP peer with `allow_ips` set caused a 500. | [#3](https://github.com/Jasonatafricanow/AutoRoute-Gateway/pull/3): reject `Origin` / foreign `Host`, `hmac.compare_digest`, refuse non-IP peers. | [`tests/test_api.py`](tests/test_api.py) |
| The loopback check treated the literal host `testclient` as local, a test-only shortcut that also worked in production. | [#5](https://github.com/Jasonatafricanow/AutoRoute-Gateway/pull/5) | `tests/test_api.py` |
| Two processes writing one SQLite store: not checked before. | [#5](https://github.com/Jasonatafricanow/AutoRoute-Gateway/pull/5) adds a test that every event is kept. | [`tests/test_sqlite_multiprocess.py`](tests/test_sqlite_multiprocess.py) |

## 4. Rules a change must keep

- Never retry across providers after the first substantive chunk was sent.
- Capability filtering happens before scoring, not after.
- Health and quota state stays scoped to the credential where the upstream reports it that way.
- No token means loopback only; test-only identities never pass production checks.
- Out of scope on purpose: model hosting, billing, prompt policy, distributed scheduling.
