# AutoRoute-Gateway

[![CI](https://github.com/Jasonatafricanow/AutoRoute-Gateway/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Jasonatafricanow/AutoRoute-Gateway/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-%E2%89%A53.11-3776AB?logo=python&logoColor=white)
![Version](https://img.shields.io/badge/version-0.3.1-555)

**An OpenAI-compatible LLM gateway that stays correct when providers fail halfway.**

- **Capability before scoring.** Candidates that lack streaming, tools, vision or enough context are dropped before any preference logic runs.
- **Credential, not provider, is the unit of health.** One exhausted or invalid key does not take down every key for that provider.
- **A hard response-commit point.** Fallback is legal only before output reaches the client; after that the gateway reports `PARTIAL_STREAM_FAILURE` instead of stitching two models' answers together.

```bash
python -m pip install -e ".[dev]"
python -m tools.run_gateway --config gateway.yaml --env .env
```

---

AutoRoute-Gateway is a capability-aware LLM gateway for routing requests across multiple
providers and credentials while preserving explicit failure and response-commit semantics.

The project is primarily about **routing correctness under partial failure**, not about
claiming that one scoring formula can always choose the objectively best model.

One-page architecture map (module dependencies, interface contracts, pitfalls already hit): [ARCHITECTURE.md](ARCHITECTURE.md).

## Core boundaries

```text
request
  -> virtual model / capability requirements
  -> compatible provider+credential candidates
  -> candidate scoring
  -> executor / fallback
  -> response commit boundary
```

Three distinctions drive the design:

1. **Provider != Credential**  
   Health/quota/auth state is tracked at credential scope where appropriate. One exhausted
   or invalid key should not automatically disable every credential for the provider.

2. **Capability before scoring**  
   Streaming, tools, vision and context requirements filter incompatible candidates before
   preference/scoring logic is applied.

3. **Pre-commit failure != post-commit failure**  
   Before substantive output is committed to the client, fallback can remain legal. After
   response content is committed, silently switching providers risks constructing a mixed
   response that no upstream produced, so the gateway surfaces a partial-stream failure.

## Request flow

```mermaid
flowchart TB
  R["OpenAI-compatible request"] --> V["Virtual Model Resolver"]
  V --> CG["Capability Gate<br/>drop candidates that lack<br/>vision / tools / context"]
  CG --> S["Candidate Builder / Scorer<br/>provider × credential × model"]
  S --> E["Executor + Fallback Engine"]
  E -->|"failure before response commit"| N["next legal candidate"]
  N --> E
  E -->|"failure after response commit"| P["PARTIAL_STREAM_FAILURE"]:::bad
  E -->|"success"| OK["response"]:::good
  classDef bad fill:#fde2e1,stroke:#c0392b,color:#7b241c
  classDef good fill:#e3f4e8,stroke:#2e7d4f,color:#1b4d31
```

## Audit corrections

A later review found several correctness problems in the first public release. The repair
commit `fix: close SQLite, stream fallback, and Codex executor P1s (#2)` records the
current corrections:

- nullable SQLite scope keys are normalized consistently;
- role-only/non-substantive stream events do not prematurely close the fallback window;
- the optional Codex CLI executor runs with isolated cwd and sanitized inherited environment;
- Codex CLI fallback is **disabled by default** and removed from the default route;
- regressions cover the corrected SQLite, stream and executor boundaries.

The CLI executor remains an explicit opt-in adapter, not a guaranteed last-resort production
path.

Before enabling it, note that `--sandbox read-only` still lets the CLI **read** any file the
gateway's OS user can read, including the `.env` holding upstream keys and the Codex home.
A gateway client can steer that through the prompt, so run the executor under a separate OS
user or container that cannot see the gateway directory.

Without `server.auth.token`, the gateway serves loopback peers only and additionally refuses
requests carrying `Origin` or a non-loopback `Host`, so a web page in a local browser cannot
reach it via cross-origin requests or DNS rebinding. Behind a same-host reverse proxy every
peer looks like loopback: configure a token in that case.

## Bounded completeness

The gateway is intentionally narrow. Its completeness is defined by the routing contract,
not by reproducing the surrounding features of a model platform.

It owns:

- capability filtering before candidate scoring;
- provider/credential separation and credential-scoped health state;
- fallback decisions before response commit;
- explicit partial-stream failure after response commit;
- adapter-specific provider error normalization;
- persisted routing/health state needed by those decisions.

It deliberately leaves model hosting, prompt/application policy, billing, distributed
scheduling and general agent orchestration outside the gateway. Those omissions reduce
authority and state surface rather than representing unfinished routing behavior.

The relevant review question is therefore whether the covered routing/failure contracts
hold under tests and captured provider behavior, not how many providers or abstraction
layers exist in the repository.

## Verification

GitHub Actions installs the package with development dependencies and runs `pytest -q` on
pushes and pull requests.

```bash
python -m pip install -e ".[dev]"
python -m pytest -q
```

The repository also contains:

- `docs/SPEC.md` — routing/domain contract;
- `docs/REAL_TRANSPORT_CONTRACT.md` — captured transport assumptions;
- `docs/PROVIDER_CAPABILITY_CONFORMANCE_MATRIX.yaml` — capability records;
- `tools/smoke_test.py` and `tools/capture_proxy.py` — verification utilities.

## Run

```powershell
Copy-Item examples\gateway.yaml.example gateway.yaml
Copy-Item examples\.env.example .env
python -m tools.run_gateway --config gateway.yaml --env .env
```

Default service binding is loopback.

Main endpoints:

- `POST /v1/chat/completions`
- `GET /v1/models`
- `GET /health`
- `GET /ready`
- `GET /providers`
- `GET /routes`

## Scope / non-claims

This repository demonstrates routing, credential isolation, fallback and streaming commit
semantics under the covered adapters/tests. It does not claim:

- that its scorer is universally optimal across workloads;
- provider-independent behavior that has not been captured/verified for a provider;
- zero-downtime distributed gateway operation;
- that the optional CLI executor should be enabled in a default production route.

## Layout

```text
gateway/     routing/domain/provider/executor/state/API code
tests/       routing, fallback and regression tests
docs/        contracts and capability records
examples/    configuration templates
tools/       runner, smoke and capture utilities
```

Python 3.11+ · FastAPI · httpx · SQLite-backed state · pytest

MIT — see [LICENSE](LICENSE).
