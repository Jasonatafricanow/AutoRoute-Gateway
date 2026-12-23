"""Security regression tests for P1-39, P2-42, P2-43, and P3 hardening."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from gateway.api import openai as openai_api
from gateway.app import create_app
from gateway.capture import CaptureRecorder, _forward_headers, create_capture_app
from gateway.config import ConfigError, load_gateway_config
from gateway.config.loader import _validate
from gateway.config.schema import SecretResolver, ServerConfig
from gateway.domain.model import ConcreteModel
from gateway.executors.codex import CodexExecutor
from gateway.policy.error_classifier import ErrorClass
from gateway.providers.base import UpstreamHttpError
from gateway.providers.openai_compatible import OpenAiCompatibleAdapter
from gateway.service import GatewayService, _sanitize
from gateway.state.sqlite import SqliteStateStore
from tools import capture_proxy

from .fakes import FakeAdapter, FakeStream, chunk, completion_body, make_test_config, make_test_resolver, workdir


# --- P1-39: Auth token loading & non-loopback enforcement ---


def test_load_gateway_config_resolves_auth_token_from_dotenv_before_validation(monkeypatch):
    monkeypatch.delenv("GATEWAY_AUTH_TOKEN", raising=False)
    tmp = workdir("p1-39-dotenv")
    yaml_path = tmp / "gateway.yaml"
    yaml_path.write_text(
        """
server:
  bind: 0.0.0.0
  port: 8700
  allow_ips: ["192.0.2.0/24"]
routes:
  gateway-fast:
    providers: [amd]
providers:
  amd:
    type: openai_compatible
    base_url: https://amd.test/v1
    models: [{id: DS-Flash, default: true, capabilities: [text]}]
    keys: [{id: amd-01, env: AMD_API_KEY}]
""",
        encoding="utf-8",
    )
    env_path = tmp / ".env"
    env_path.write_text(
        "AMD_API_KEY=sk-test-amd-123456\nGATEWAY_AUTH_TOKEN=strong-dotenv-token-987654\n",
        encoding="utf-8",
    )
    cfg, _resolver = load_gateway_config(yaml_path, env_path)
    assert cfg.server.auth_token == "strong-dotenv-token-987654"


def test_load_gateway_config_rejects_unexpanded_placeholder_token(monkeypatch):
    monkeypatch.delenv("GATEWAY_AUTH_TOKEN", raising=False)
    tmp = workdir("p1-39-unexpanded")
    yaml_path = tmp / "gateway.yaml"
    yaml_path.write_text(
        """
server:
  bind: 127.0.0.1
  auth:
    token: ${GATEWAY_AUTH_TOKEN}
routes:
  gateway-fast:
    providers: [amd]
providers:
  amd:
    type: openai_compatible
    base_url: https://amd.test/v1
    models: [{id: DS-Flash, default: true, capabilities: [text]}]
    keys: [{id: amd-01, env: AMD_API_KEY}]
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="unexpanded"):
        load_gateway_config(yaml_path)


def test_load_gateway_config_expands_placeholder_when_in_dotenv(monkeypatch):
    monkeypatch.delenv("GATEWAY_AUTH_TOKEN", raising=False)
    tmp = workdir("p1-39-expand")
    yaml_path = tmp / "gateway.yaml"
    yaml_path.write_text(
        """
server:
  bind: 0.0.0.0
  auth:
    token: ${GATEWAY_AUTH_TOKEN}
routes:
  gateway-fast:
    providers: [amd]
providers:
  amd:
    type: openai_compatible
    base_url: https://amd.test/v1
    models: [{id: DS-Flash, default: true, capabilities: [text]}]
    keys: [{id: amd-01, env: AMD_API_KEY}]
""",
        encoding="utf-8",
    )
    env_path = tmp / ".env"
    env_path.write_text("GATEWAY_AUTH_TOKEN=expanded-strong-token-999\n", encoding="utf-8")
    cfg, _ = load_gateway_config(yaml_path, env_path)
    assert cfg.server.auth_token == "expanded-strong-token-999"


@pytest.mark.parametrize(
    "bind,allow_ips,token",
    [
        ("0.0.0.0", [], None),
        ("0.0.0.0", [], ""),
        ("0.0.0.0", [], "short-tok"),
        ("0.0.0.0", [], "aaaaaaaaaaaaaaaaaaaa"),
        ("::", [], None),
        ("192.0.2.10", [], None),
        ("127.0.0.1", ["192.0.2.0/24"], None),
        ("127.0.0.1", ["192.0.2.0/24"], "weak"),
        ("127.0.0.1", [], "${GATEWAY_AUTH_TOKEN}"),
    ],
)
def test_validate_and_create_app_reject_insecure_server_configs(bind, allow_ips, token):
    base = make_test_config()
    cfg = type(base)(
        routes=base.routes,
        providers=base.providers,
        server=ServerConfig(bind=bind, port=8700, database_path=":memory:", auth_token=token, allow_ips=allow_ips),
    )
    with pytest.raises(ConfigError):
        _validate(cfg)
    with pytest.raises(ConfigError):
        create_app(cfg, make_test_resolver(), SqliteStateStore(":memory:"))


def test_validate_allows_non_loopback_with_strong_token():
    base = make_test_config()
    cfg = type(base)(
        routes=base.routes,
        providers=base.providers,
        server=ServerConfig(
            bind="0.0.0.0",
            port=8700,
            database_path=":memory:",
            auth_token="s3cr3t-str0ng-t0k3n-987654",
            allow_ips=["192.0.2.0/24"],
        ),
    )
    _validate(cfg)


# --- P2-42: capture_proxy auth, browser forgery, IP ACL, hop-by-hop headers ---


def test_capture_app_requires_strong_auth_for_non_loopback_bind():
    tmp = workdir("p2-42-nonloopback")
    recorder = CaptureRecorder(tmp / "cap.jsonl")
    with pytest.raises(ConfigError):
        create_capture_app(recorder, bind="0.0.0.0", auth_token=None)
    with pytest.raises(ConfigError):
        create_capture_app(recorder, bind="0.0.0.0", auth_token="short")


def test_capture_proxy_cli_refuses_non_loopback_without_auth(monkeypatch, capsys):
    monkeypatch.delenv("CAPTURE_PROXY_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("GATEWAY_AUTH_TOKEN", raising=False)
    tmp = workdir("p2-42-cli")
    rc = capture_proxy.main(["--host", "0.0.0.0", "--out", str(tmp / "cap.jsonl")])
    assert rc == 2
    assert "configuration error" in capsys.readouterr().err


def test_capture_app_enforces_bearer_auth_and_ip_acl():
    tmp = workdir("p2-42-auth")
    recorder = CaptureRecorder(tmp / "cap.jsonl")
    token = "capture-strong-token-abcdef1234"
    app = create_capture_app(
        recorder,
        upstream=None,
        auth_token=token,
        allow_ips=["192.0.2.10"],
        bind="0.0.0.0",
    )
    payload = {"model": "gateway-fast", "messages": [{"role": "user", "content": "hi"}]}

    denied_auth = TestClient(app, base_url="http://192.0.2.10", client=("192.0.2.10", 50000))
    assert denied_auth.post("/v1/chat/completions", json=payload).status_code == 401

    denied_ip = TestClient(app, base_url="http://192.0.2.99", client=("192.0.2.99", 50000))
    assert (
        denied_ip.post("/v1/chat/completions", json=payload, headers={"Authorization": f"Bearer {token}"}).status_code
        == 403
    )

    allowed = TestClient(app, base_url="http://192.0.2.10", client=("192.0.2.10", 50000))
    assert (
        allowed.post("/v1/chat/completions", json=payload, headers={"Authorization": f"Bearer {token}"}).status_code
        == 200
    )


def test_capture_app_refuses_browser_forgery_when_tokenless():
    tmp = workdir("p2-42-forged")
    recorder = CaptureRecorder(tmp / "cap.jsonl")
    app = create_capture_app(recorder, upstream=None)
    client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    payload = {"model": "gateway-fast", "messages": [{"role": "user", "content": "hi"}]}

    assert client.post("/v1/chat/completions", json=payload, headers={"Host": "evil.example:8701"}).status_code == 403
    assert client.post("/v1/chat/completions", json=payload, headers={"Origin": "https://evil.example"}).status_code == 403


def test_capture_forward_headers_strips_hop_by_hop_and_connection_listed():
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/v1/chat/completions",
        "headers": [
            (b"host", b"127.0.0.1:8701"),
            (b"content-type", b"application/json"),
            (b"content-length", b"42"),
            (b"connection", b"keep-alive, X-Custom-Hop, X-Another-Hop"),
            (b"keep-alive", b"timeout=5"),
            (b"transfer-encoding", b"chunked"),
            (b"te", b"trailers"),
            (b"upgrade", b"h2c"),
            (b"proxy-authorization", b"Basic secret"),
            (b"proxy-connection", b"keep-alive"),
            (b"trailer", b"Expires"),
            (b"x-custom-hop", b"drop-me"),
            (b"x-another-hop", b"drop-me-too"),
            (b"x-trace-id", b"keep-me"),
        ],
    }
    req = Request(scope)
    forwarded = {k.lower(): v for k, v in _forward_headers(req).items()}
    assert forwarded == {"content-type": "application/json", "x-trace-id": "keep-me"}


# --- P2-43: Secret redaction & auth error body stripping ---


def test_openai_adapter_drops_raw_body_on_401_and_403():
    adapter = OpenAiCompatibleAdapter(
        "amd",
        "https://amd.test/v1",
        [ConcreteModel("DS-Flash", "amd")],
    )
    for status in (401, 403):
        req = httpx.Request("POST", "https://amd.test/v1/chat/completions")
        resp = httpx.Response(
            status,
            request=req,
            text="Invalid credentials: Bearer sk-live-supersecret999999 AIzaSySecretKey1234567890",
        )
        err = adapter._classify_http_error(httpx.HTTPStatusError(str(status), request=req, response=resp))
        assert err.status == status
        assert "sk-live" not in err.body_text
        assert "AIzaSy" not in err.body_text
        assert str(status) in err.body_text


def test_sanitize_redacts_bearer_sk_aiza_and_active_secrets():
    text = (
        "auth failed for Bearer tok-very-secret-123 and bearer another-secret, "
        "key sk-proj-abc123456789, goog AIzaSyAbCdEfGhIjKlMnOpQrSt, "
        "active custom-secret-value-999"
    )
    sanitized = _sanitize(text, secrets=["custom-secret-value-999"])
    assert "tok-very-secret-123" not in sanitized
    assert "another-secret" not in sanitized
    assert "sk-proj-abc123456789" not in sanitized
    assert "AIzaSyAbCdEfGhIjKlMnOpQrSt" not in sanitized
    assert "custom-secret-value-999" not in sanitized
    assert "Bearer [REDACTED]" in sanitized


def test_service_candidate_failure_drops_401_403_body_and_redacts_other_errors():
    cfg = make_test_config()
    resolver = SecretResolver({"AMD_API_KEY": "my-real-amd-secret-9999"})
    svc = GatewayService(cfg, resolver, SqliteStateStore(":memory:"))

    auth_fail = svc._candidate_failure(UpstreamHttpError(401, "Rejected key my-real-amd-secret-9999 sk-abc12345"))
    assert auth_fail.error_class == ErrorClass.AUTH
    assert "my-real-amd-secret-9999" not in auth_fail.message
    assert "sk-abc12345" not in auth_fail.message
    assert "401" in auth_fail.message

    srv_fail = svc._candidate_failure(UpstreamHttpError(500, "echo Bearer my-real-amd-secret-9999 and sk-leak99999"))
    assert "my-real-amd-secret-9999" not in srv_fail.message
    assert "sk-leak99999" not in srv_fail.message


# --- P3: Request size limit, pre-commit SSE cap, Codex orphan process kill, privacy scrub ---


def test_openai_endpoint_rejects_oversized_request_body(monkeypatch):
    monkeypatch.setattr(openai_api, "MAX_REQUEST_BODY_BYTES", 256)
    cfg = make_test_config()
    store = SqliteStateStore(":memory:")
    svc = GatewayService(cfg, make_test_resolver(), store)
    svc._adapters = {"amd": FakeAdapter("amd", script=[completion_body("ok")])}
    app = create_app(cfg, make_test_resolver(), store, service=svc)
    client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))

    big_payload = {"model": "gateway-fast", "messages": [{"role": "user", "content": "x" * 1000}]}
    resp = client.post("/v1/chat/completions", json=big_payload)
    assert resp.status_code == 413
    assert resp.json()["error"]["code"] == "payload_too_large"

    # Also verify streaming/chunked requests without Content-Length are rejected.
    def gen():
        yield b'{"model":"gateway-fast","messages":[{"role":"user","content":"'
        for _ in range(10):
            yield b"a" * 50
        yield b'"}]}'

    resp_chunked = client.post(
        "/v1/chat/completions",
        content=gen(),
        headers={"Content-Type": "application/json"},
    )
    assert resp_chunked.status_code == 413
    assert resp_chunked.json()["error"]["code"] == "payload_too_large"


@pytest.mark.asyncio
async def test_chat_stream_caps_precommit_sse_buffer_and_falls_back(monkeypatch):
    import gateway.service as service_mod

    monkeypatch.setattr(service_mod, "MAX_PRECOMMIT_SSE_EVENTS", 5)
    cfg = make_test_config()
    store = SqliteStateStore(":memory:")
    svc = GatewayService(cfg, make_test_resolver(), store)
    closed = {"runaway": False}

    class RunawayAdapter:
        async def chat_completions_stream(self, payload, secret, model):
            try:
                for _ in range(100):
                    yield {"data": {"choices": [{"delta": {"role": "assistant"}}]}}
            finally:
                closed["runaway"] = True

    class HealthyAdapter:
        async def chat_completions_stream(self, payload, secret, model):
            yield {"data": chunk("ok-after-cap")}
            yield {"data": "[DONE]"}

    svc._adapters = {"amd": RunawayAdapter(), "modelscope": HealthyAdapter(), "opencode": HealthyAdapter()}
    events = [
        ev
        async for ev in svc.chat_stream(
            "gateway-fast",
            {"messages": [{"role": "user", "content": "hi"}], "stream": True},
        )
    ]
    assert closed["runaway"] is True
    assert any(
        isinstance(ev.get("data"), dict)
        and ev["data"]["choices"][0]["delta"].get("content") == "ok-after-cap"
        for ev in events
    )


def test_codex_executor_kills_and_waits_on_timeout(monkeypatch):
    monkeypatch.setattr("gateway.executors.codex.EXEC_TIMEOUT_SECONDS", 0.01)

    async def run():
        proc = MagicMock()
        proc.communicate = AsyncMock(side_effect=asyncio.TimeoutError)
        proc.kill = MagicMock()
        proc.wait = AsyncMock(return_value=-9)

        with patch("gateway.executors.codex.asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)):
            result = await CodexExecutor(enabled=True).execute({"messages": [{"role": "user", "content": "slow"}]})

        proc.kill.assert_called_once()
        proc.wait.assert_awaited_once()
        return result

    result = asyncio.run(run())
    assert result["ok"] is False
    assert result["error_class"] == "timeout"


def test_restart_scripts_contain_no_hardcoded_personal_paths_or_ids():
    repo_root = Path(__file__).resolve().parent.parent
    forbidden = ("C:\\workspace\\model-gateway", "gateway-node", "ra-gateway-node")
    for name in ("restart-gateway-launcher.py", "restart-model-gateway.bat", "restart-model-gateway-inner.bat"):
        text = (repo_root / name).read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"{token!r} leaked in {name}"
