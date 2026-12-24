# AutoRoute-Gateway

[![CI](https://github.com/Jasonatafricanow/AutoRoute-Gateway/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Jasonatafricanow/AutoRoute-Gateway/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-%E2%89%A53.11-3776AB?logo=python&logoColor=white)
![Version](https://img.shields.io/badge/version-0.3.1-555)

[LLM Guide (llms.txt)](llms.txt)

**An OpenAI-compatible LLM routing gateway that stays semantically honest when upstream providers fail halfway through a stream.**

<p align="center">
  <img src="docs/images/pre-commit-fallback.svg" width="880" alt="Naive LLM proxy mid-stream splicing vs AutoRoute-Gateway hard response-commit boundary and credential-scoped health">
</p>

Most multi-provider proxies treat fallback as a blind retry loop — accidentally routing vision/tool calls to models that drop them, blacklisting an entire provider because one API key hit quota, or silently stitching Model B's text onto the half-streamed output of Model A. **AutoRoute-Gateway** enforces strict routing and stream-commit contracts.

---

## Why AutoRoute-Gateway

| Pain Point in Naive LLM Proxies | What AutoRoute-Gateway Enforces |
| :--- | :--- |
| **Mid-stream failure stitches two models together** | **Hard response-commit boundary.** Fallback is legal only *before* substantive output reaches the client (role-only SSE deltas don't close the window prematurely); once committed, it returns `PARTIAL_STREAM_FAILURE` instead of corrupting the answer. |
| **One exhausted key disables the whole provider** | **Credential ≠ Provider.** Health, auth, and quota states are tracked per credential so healthy backup keys keep serving traffic. |
| **Preference scoring picks incompatible models** | **Capability gate before scoring.** Candidates missing required streaming, tool-calling, vision, or context window are filtered out *before* scoring runs. |
| **Localhost gateway exposed to browser DNS rebinding** | **Loopback origin/host hardening.** Without `server.auth.token`, loopback mode rejects non-loopback `Host` and `Origin` headers; opt-in CLI executors stay off by default. |

---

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

---

## 30-Second Quickstart

```bash
python -m pip install -e ".[dev]"
cp examples/gateway.yaml.example gateway.yaml
cp examples/.env.example .env
python -m tools.run_gateway --config gateway.yaml --env .env   # binds loopback by default
```

Verify routing, SQLite scope normalization, and stream-commit contracts offline:

```bash
python -m pytest -q
```

Main endpoints: `POST /v1/chat/completions` · `GET /v1/models` · `GET /health` · `GET /ready` · `GET /providers` · `GET /routes`.

---

## Honest Scope & Documentation

AutoRoute-Gateway focuses on **routing correctness under partial failure** — it deliberately leaves model hosting, billing, prompt policy, distributed clustering, and universal scorer optimality claims outside its scope.

| Document | Contents |
| :--- | :--- |
| [ARCHITECTURE.md](ARCHITECTURE.md) | One-page module map, contracts, and known pitfalls |
| [docs/ARCHITECTURE_AND_CONTRACTS.md](docs/ARCHITECTURE_AND_CONTRACTS.md) | Post-audit security/SQLite/stream fixes, CLI executor threat model, bounded completeness, and repo layout |
| [docs/SPEC.md](docs/SPEC.md) | Core routing and domain specification |
| [docs/REAL_TRANSPORT_CONTRACT.md](docs/REAL_TRANSPORT_CONTRACT.md) | Captured upstream transport behavior |
| [docs/PROVIDER_CAPABILITY_CONFORMANCE_MATRIX.yaml](docs/PROVIDER_CAPABILITY_CONFORMANCE_MATRIX.yaml) | Verified capability records |

Python 3.11+ · FastAPI · httpx · SQLite · pytest · MIT License ([LICENSE](LICENSE))
