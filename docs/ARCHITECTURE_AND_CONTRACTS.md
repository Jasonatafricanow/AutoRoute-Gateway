# AutoRoute-Gateway — Architecture, Audit Hardening & Contracts

> Detailed audit corrections, bounded-completeness contract, HTTP endpoint catalog, explicit non-claims, and repository layout moved from [README.md](../README.md).

---

## 1. Core Pipeline Boundaries

```text
request
  -> virtual model / capability requirements
  -> compatible provider+credential candidates
  -> candidate scoring
  -> executor / fallback
  -> response commit boundary
```

Three distinctions drive the design:

1. **Provider != Credential** — Health, quota, and auth state are tracked at credential scope where appropriate so one exhausted or invalid key does not take down every key for that provider.
2. **Capability before scoring** — Streaming, tools, vision, and context limits filter out incompatible candidates before any preference/scoring logic runs.
3. **Pre-commit failure != post-commit failure** — Before substantive output is committed to the client, fallback remains legal. After response content is committed, silently switching providers risks stitching two models' answers together, so the gateway surfaces `PARTIAL_STREAM_FAILURE`.

---

## 2. Audit Corrections & Security Hardening

A post-release review closed several correctness and security gaps in `fix: close SQLite, stream fallback, and Codex executor P1s (#2)`:

- nullable SQLite scope keys are normalized consistently;
- role-only / non-substantive stream events do not prematurely close the fallback window;
- the optional Codex CLI executor runs with an isolated working directory and sanitized inherited environment;
- Codex CLI fallback is **disabled by default** and removed from the default route;
- regressions cover the corrected SQLite, stream-commit, and executor boundaries.

### Opt-In CLI Executor & Loopback Auth Boundary

- The CLI executor remains an explicit opt-in adapter, not a guaranteed production fallback. Even with `--sandbox read-only`, a CLI process can read any file readable by the gateway's OS user (including `.env` holding upstream API keys); run it under a separate OS user or isolated container if enabled.
- Without `server.auth.token`, the gateway serves loopback peers only and refuses requests carrying `Origin` or a non-loopback `Host` (blocking browser cross-origin and DNS-rebinding calls). Behind a same-host reverse proxy every peer looks like loopback — always configure `server.auth.token` there.

---

## 3. Bounded Completeness & Non-Claims

AutoRoute-Gateway owns:
- capability filtering before candidate scoring;
- provider/credential separation and credential-scoped health state;
- pre-commit fallback decisions and explicit post-commit `PARTIAL_STREAM_FAILURE`;
- adapter-specific provider error normalization;
- persisted SQLite routing/health state required by those decisions.

It deliberately leaves model hosting, prompt policy, billing, distributed scheduling, and agent orchestration outside the gateway. It does **not** claim universal scorer optimality across workloads, uncaptured provider behavior, zero-downtime distributed clustering, or default-safe CLI executor operation.

---

## 4. Main HTTP Endpoints & Repository Layout

Default service binding is loopback (`127.0.0.1`):

- `POST /v1/chat/completions`
- `GET /v1/models`
- `GET /health`
- `GET /ready`
- `GET /providers`
- `GET /routes`

```text
gateway/     routing / domain / provider / executor / state / API code
tests/       routing, fallback, and regression tests
docs/        SPEC.md, REAL_TRANSPORT_CONTRACT.md, PROVIDER_CAPABILITY_CONFORMANCE_MATRIX.yaml
examples/    gateway.yaml.example & .env.example templates
tools/       run_gateway.py, smoke_test.py, capture_proxy.py
```
