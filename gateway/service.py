"""Gateway service: request pipeline orchestration.

Pipeline (§2):
    request → VirtualModel resolve → capability derivation → Candidate Builder
    → Capability Gate → Scorer → Router (sort only) → Executor → Fallback Engine

Streaming commit semantics (§8):
    - pre-commit failure (no downstream chunk yet): transparent fallback
    - post-commit failure (≥1 valid chunk sent): terminate stream, record
      PARTIAL_STREAM_FAILURE, never replay across providers
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from typing import Any, AsyncIterator, Iterable

from .config.schema import GatewayConfig, SecretResolver
from .domain.capability import CapabilitySet, required_capabilities_from_request
from .domain.candidate import RouteCandidate
from .domain.model import ConcreteModel
from .policy.error_classifier import ErrorClass, classify_error
from .executors import chat_response_from_executor
from .providers import AdapterError, ExecutorAdapter, ProviderAdapter, UpstreamHttpError
from .providers.registry import build_adapter
from .routing import (
    CandidateFailure,
    FallbackEngine,
    NoEligibleCandidateError,
    UnknownVirtualModelError,
    build_candidates,
    capability_gate,
    score_candidates,
)
from .state.store import StateStore

log = logging.getLogger("gateway")


class RequestValidationError(RuntimeError):
    pass


class PartialStreamFailure(RuntimeError):
    """Raised by chat_stream after a post-commit upstream failure was recorded.

    The stream has already delivered ≥1 chunk; no replay happens (§8). The API
    layer must terminate the SSE without a [DONE] marker.
    """

    def __init__(self, error_class: ErrorClass):
        super().__init__(f"partial stream failure ({error_class.value})")
        self.error_class = error_class


def _capabilities_from_payload(payload: dict) -> CapabilitySet:
    messages = payload.get("messages") or []
    has_vision = False
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "image_url":
                    has_vision = True
    return required_capabilities_from_request(
        stream=bool(payload.get("stream")),
        tools=bool(payload.get("tools")),
        structured_output=bool(payload.get("response_format")),
        vision_input=has_vision,
        multi_turn=bool(messages and len(messages) > 1),
        usage=bool(payload.get("stream_options", {}).get("include_usage", True) or not payload.get("stream")),
    )


def _is_valid_chunk(event: dict) -> bool:
    """A 'valid downstream chunk' (§8): substantive content or tool call."""
    data = event.get("data")
    if not isinstance(data, dict):
        return False
    if data.get("data") == "[DONE]":
        return False
    choices = data.get("choices")
    if not choices:
        return False
    delta = choices[0].get("delta") or {}
    if delta.get("content"):
        return True
    if delta.get("tool_calls"):
        return True
    if delta.get("reasoning_content"):
        return True
    return False


_BEARER_TOKEN_RE = re.compile(r"(?i)\bBearer\s+\S+")
_SK_SECRET_RE = re.compile(r"(?<![A-Za-z0-9_-])sk-[A-Za-z0-9._-]{4,}")
_AIZA_SECRET_RE = re.compile(r"(?<![A-Za-z0-9_-])AIza[0-9A-Za-z_-]{10,}")
_AUTH_KV_RE = re.compile(r"(?i)\b(x-api-key|x-goog-api-key|api[_-]?key)\s*[:=]\s*\S+")

#: Bounds for pre-commit SSE buffering before the first substantive chunk or [DONE].
MAX_PRECOMMIT_SSE_EVENTS = 64
MAX_PRECOMMIT_SSE_BYTES = 256 * 1024


def _sanitize(text: str, limit: int = 300, *, secrets: Iterable[str] | None = None) -> str:
    cleaned = text or ""
    if secrets:
        for secret in sorted({s for s in secrets if s and len(s) >= 4}, key=len, reverse=True):
            cleaned = cleaned.replace(secret, "[REDACTED]")
    cleaned = _BEARER_TOKEN_RE.sub("Bearer [REDACTED]", cleaned)
    cleaned = _SK_SECRET_RE.sub("[REDACTED]", cleaned)
    cleaned = _AIZA_SECRET_RE.sub("[REDACTED]", cleaned)
    cleaned = _AUTH_KV_RE.sub(r"\1: [REDACTED]", cleaned)
    return cleaned[:limit]


class StreamHandle:
    """Selected upstream stream with a buffered, validated prefix.

    Prefix events are not exposed until the service has observed either a
    substantive chunk or a clean [DONE]. This preserves cross-provider
    fallback when an upstream emits metadata/role events and then fails before
    producing client-visible content.
    """

    def __init__(
        self,
        candidate: RouteCandidate,
        events: AsyncIterator[dict],
        buffered: list[dict],
    ):
        self.candidate = candidate
        self._events = events
        self._buffered = list(buffered)
        self.committed = False

    async def __aiter__(self) -> AsyncIterator[dict]:
        for event in self._buffered:
            if _is_valid_chunk(event):
                self.committed = True
            yield event
        self._buffered.clear()

        async for event in self._events:
            if not self.committed and _is_valid_chunk(event):
                self.committed = True
            yield event


class GatewayService:
    def __init__(
        self,
        config: GatewayConfig,
        resolver: SecretResolver,
        store: StateStore,
        fallback: FallbackEngine | None = None,
    ):
        self.config = config
        self.resolver = resolver
        self.store = store
        self.fallback = fallback or FallbackEngine(store)
        self._adapters: dict[str, ProviderAdapter] = {}
        self._executors: dict[str, ExecutorAdapter] = {}
        self._build_adapters()

    # --- adapters ---
    def _build_adapters(self) -> None:
        for pid, pc in self.config.providers.items():
            if not pc.enabled:
                continue
            if pc.type == "executor":
                if self.config.codex_enabled and pid == "codex":
                    from .executors import CodexExecutor

                    self._executors[pid] = CodexExecutor(enabled=True)
                continue
            models = [ConcreteModel(model_id=m.id, provider_id=pid, capabilities=m.capabilities) for m in pc.models]
            self._adapters[pid] = build_adapter(pc.type, pid, pc.base_url or "", models)

    def adapter_for(self, candidate: RouteCandidate) -> ProviderAdapter:
        return self._adapters[candidate.provider_id]

    def executor_for(self, candidate: RouteCandidate) -> ExecutorAdapter:
        exc = self._executors.get(candidate.provider_id)
        if exc is None:
            raise AdapterError(f"no executor for provider {candidate.provider_id!r}")
        return exc

    # --- helpers ---
    def _secret(self, candidate: RouteCandidate) -> str:
        key_cfg = self.config.providers[candidate.provider_id]
        key = next(k for k in key_cfg.keys if k.id == candidate.credential_id)
        return self.resolver.require(key.env)

    def _active_secrets(self) -> list[str]:
        secrets: list[str] = []
        if self.config.server.auth_token:
            secrets.append(self.config.server.auth_token)
        for pc in self.config.providers.values():
            for key in pc.keys:
                val = self.resolver.resolve(key.env)
                if val:
                    secrets.append(val)
        return secrets

    def _candidate_failure(self, exc: Exception, active_secrets: Iterable[str] | None = None) -> CandidateFailure:
        secrets = self._active_secrets()
        if active_secrets:
            secrets.extend(active_secrets)
        if isinstance(exc, UpstreamHttpError):
            error_class = classify_error(exc.status, exc.body_text, exc.headers)
            if exc.status in (401, 403):
                message = f"upstream auth error (HTTP {exc.status})"
            else:
                message = _sanitize(exc.body_text, secrets=secrets)
            return CandidateFailure(error_class, status=exc.status, message=message)
        if isinstance(exc, AdapterError):
            error_class = classify_error(None, str(exc))
            return CandidateFailure(error_class, message=_sanitize(str(exc), secrets=secrets))
        return CandidateFailure(ErrorClass.SERVER, message=_sanitize(str(exc), secrets=secrets))

    # --- main entry: non-stream ---
    async def chat(self, virtual_model: str, payload: dict) -> dict:
        request_id = str(uuid.uuid4())
        required = _capabilities_from_payload(payload)
        candidates = build_candidates(virtual_model, self.config)
        candidates = capability_gate(candidates, required)
        if not candidates:
            raise RequestValidationError(
                f"no candidate satisfies required capabilities {sorted(c.value for c in required)} for {virtual_model!r}"
            )
        scored = score_candidates(candidates, self.store)
        holder: dict = {}

        async def attempt(candidate: RouteCandidate) -> dict:
            if candidate.executor_type == "cli":
                executor = self.executor_for(candidate)
                try:
                    result = await executor.execute(payload)
                except Exception as exc:  # noqa: BLE001
                    raise self._candidate_failure(exc) from exc
                if not result.get("ok"):
                    raise AdapterError(result.get("message", "executor failed"))
                body = chat_response_from_executor(virtual_model, result)
                holder["body"] = body
                return body
            adapter = self.adapter_for(candidate)
            secret = self._secret(candidate)
            try:
                body = await adapter.chat_completions(payload, secret, candidate.concrete_model.model_id)
            except Exception as exc:  # noqa: BLE001
                raise self._candidate_failure(exc, active_secrets=[secret]) from exc
            body = dict(body)
            body["model"] = virtual_model
            holder["body"] = body
            return body

        await self.fallback.run(virtual_model, scored, attempt, request_id)
        # attempt events were recorded by the engine itself; nothing to replay here
        return holder["body"]

    # --- main entry: stream ---
    async def chat_stream(
        self,
        virtual_model: str,
        payload: dict,
    ) -> AsyncIterator[dict]:
        request_id = str(uuid.uuid4())
        required = _capabilities_from_payload(payload)
        candidates = build_candidates(virtual_model, self.config)
        candidates = capability_gate(candidates, required)
        if not candidates:
            raise RequestValidationError(
                f"no candidate satisfies required capabilities "
                f"{sorted(c.value for c in required)} for {virtual_model!r}"
            )

        scored = score_candidates(candidates, self.store)
        selected: StreamHandle | None = None
        attempts = 0

        for sc in scored:
            candidate = sc.candidate
            if not sc.usable or not self.fallback._eligible(candidate):  # noqa: SLF001
                continue

            if attempts >= self.fallback._policy.hard_attempt_ceiling:  # noqa: SLF001
                raise NoEligibleCandidateError(virtual_model, attempts)
            attempts += 1

            adapter = self.adapter_for(candidate)
            secret = self._secret(candidate)
            buffered: list[dict] = []
            buffered_bytes = 0
            events: AsyncIterator[dict] | None = None

            try:
                events = adapter.chat_completions_stream(
                    payload,
                    secret,
                    candidate.concrete_model.model_id,
                )

                while True:
                    event = await events.__anext__()
                    buffered.append(event)
                    buffered_bytes += len(json.dumps(event, ensure_ascii=False).encode("utf-8"))

                    # A clean terminal event is a successful (possibly empty)
                    # stream. Otherwise wait for substantive output before
                    # selecting this provider.
                    if event.get("data") == "[DONE]" or _is_valid_chunk(event):
                        selected = StreamHandle(candidate, events, buffered)
                        break

                    if len(buffered) >= MAX_PRECOMMIT_SSE_EVENTS or buffered_bytes > MAX_PRECOMMIT_SSE_BYTES:
                        raise AdapterError("pre-commit SSE buffer limit exceeded")

            except StopAsyncIteration:
                aclose = getattr(events, "aclose", None)
                if aclose is not None:
                    await aclose()
                self.store.record_route_event(
                    {
                        "request_id": request_id,
                        "virtual_model": virtual_model,
                        "attempt": attempts,
                        "provider_id": candidate.provider_id,
                        "credential_id": candidate.credential_id,
                        "model": candidate.concrete_model.model_id,
                        "error_class": "server",
                        "action": "next_candidate",
                    }
                )
                selected = None
                continue
            except Exception as exc:  # noqa: BLE001
                aclose = getattr(events, "aclose", None)
                if aclose is not None:
                    await aclose()
                # Buffered metadata has not reached the caller. This remains a
                # pre-commit failure and may fall through to another provider.
                failure = self._candidate_failure(exc, active_secrets=[secret])
                self.fallback._apply_failure(candidate, failure)  # noqa: SLF001
                self.store.record_route_event(
                    {
                        "request_id": request_id,
                        "virtual_model": virtual_model,
                        "attempt": attempts,
                        "provider_id": candidate.provider_id,
                        "credential_id": candidate.credential_id,
                        "model": candidate.concrete_model.model_id,
                        "error_class": failure.error_class.value,
                        "action": "next_candidate",
                    }
                )
                selected = None
                continue

            if selected is not None:
                break

        if selected is None:
            raise NoEligibleCandidateError(virtual_model, attempts)

        try:
            async for event in selected:
                if event.get("data") == "[DONE]":
                    self.store.record_route_event(
                        {
                            "request_id": request_id,
                            "virtual_model": virtual_model,
                            "attempt": attempts,
                            "provider_id": selected.candidate.provider_id,
                            "credential_id": selected.candidate.credential_id,
                            "model": selected.candidate.concrete_model.model_id,
                            "error_class": None,
                            "action": "success",
                        }
                    )
                yield event
        except Exception as exc:  # noqa: BLE001
            failure = self._candidate_failure(exc)
            action = (
                "partial_stream_failure"
                if selected.committed
                else "next_candidate"
            )
            log.warning(
                "stream failure request=%s provider=%s key=%s model=%s "
                "committed=%s error=%s",
                request_id,
                selected.candidate.provider_id,
                selected.candidate.credential_id,
                selected.candidate.concrete_model.model_id,
                selected.committed,
                failure.error_class.value,
            )
            self.store.record_route_event(
                {
                    "request_id": request_id,
                    "virtual_model": virtual_model,
                    "attempt": attempts,
                    "provider_id": selected.candidate.provider_id,
                    "credential_id": selected.candidate.credential_id,
                    "model": selected.candidate.concrete_model.model_id,
                    "error_class": failure.error_class.value,
                    "action": action,
                }
            )
            if selected.committed:
                raise PartialStreamFailure(failure.error_class) from exc
            raise NoEligibleCandidateError(
                virtual_model,
                attempts,
                failure.error_class,
            ) from exc

    # --- models / status ---
    def list_virtual_models(self) -> list[dict]:
        return [{"id": name, "object": "model", "owned_by": "gateway"} for name in self.config.routes]

    def routes_overview(self) -> dict:
        return {
            name: [{"provider": s.provider, "model": s.model} for s in route.steps]
            for name, route in self.config.routes.items()
        }

    def providers_overview(self) -> dict:
        overview = {}
        snapshot = self.store.snapshot()
        for pid, pc in self.config.providers.items():
            provider_info: dict[str, Any] = {
                "type": pc.type,
                "base_url": pc.base_url,
                "enabled": pc.enabled,
                "models": [{"id": m.id, "capabilities": sorted(c.value for c in m.capabilities)} for m in pc.models],
                "keys": [],
            }
            for k in pc.keys:
                subject_key = (pid, k.id, None)
                cred_rows = [r for r in snapshot["credential"] if r["provider_id"] == pid and r["credential_id"] == k.id]
                provider_info["keys"].append(
                    {
                        "id": k.id,
                        "env": k.env,
                        "priority": k.priority,
                        "reserve": k.reserve,
                        "state": cred_rows[0]["state"] if cred_rows else "ENABLED",
                    }
                )
            overview[pid] = provider_info
        return overview

    async def aclose(self) -> None:
        for adapter in self._adapters.values():
            close = getattr(adapter, "aclose", None)
            if close:
                await close()