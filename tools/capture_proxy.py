"""Run the Phase 0 recording gateway / capture proxy (§19).

Usage:
    python -m tools.capture_proxy --port 8701 --out capture/real_hermes.jsonl
    python -m tools.capture_proxy --port 8701 --out capture/real_dsh.jsonl --upstream http://127.0.0.1:8700
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime

import uvicorn

from gateway.capture import CaptureRecorder, create_capture_app
from gateway.config.schema import ConfigError


def _parse_allow_ips(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [entry.strip() for entry in raw.split(",") if entry.strip()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 0 recording gateway")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8701)
    parser.add_argument("--out", required=True, help="JSONL capture output (schema only, no prompt content)")
    parser.add_argument("--upstream", default=None, help="optional upstream gateway to relay to (capture proxy mode)")
    parser.add_argument(
        "--auth-token",
        default=None,
        help="Bearer auth token (REQUIRED for non-loopback --host or --allow-ips; falls back to CAPTURE_PROXY_AUTH_TOKEN / GATEWAY_AUTH_TOKEN)",
    )
    parser.add_argument(
        "--allow-ips",
        default=None,
        help="Comma-separated allow-listed client IPs/CIDRs (empty = loopback only)",
    )
    args = parser.parse_args(argv)

    auth_token = (
        args.auth_token
        or os.environ.get("CAPTURE_PROXY_AUTH_TOKEN")
        or os.environ.get("GATEWAY_AUTH_TOKEN")
        or None
    )
    allow_ips = _parse_allow_ips(args.allow_ips)

    out_path = args.out.replace("{ts}", datetime.now().strftime("%Y%m%d_%H%M%S"))
    recorder = CaptureRecorder(out_path)
    try:
        app = create_capture_app(
            recorder,
            args.upstream,
            auth_token=auth_token,
            allow_ips=allow_ips,
            bind=args.host,
        )
    except ConfigError as exc:
        print(f"[recording-gateway] configuration error: {exc}", file=sys.stderr)
        return 2

    print(f"[recording-gateway] listening on http://{args.host}:{args.port} → capture: {out_path}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
