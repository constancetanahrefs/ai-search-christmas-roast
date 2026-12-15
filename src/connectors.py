"""One entry point for every Ahrefs call: `invoke(cap_id, args, secret=...)`.

The app modules were written against a "connector" layer that names each Ahrefs operation
with a capability id such as "ahrefs_brand_radar.ai_responses_results" and takes a JSON args
object. This file keeps that interface and routes the call to one of two backends:

  AHREFS_BACKEND=api_v3     (default) Ahrefs public REST API v3 at https://api.ahrefs.com/v3,
                            authenticated with AHREFS_API_KEY. The translation from capability
                            ids + args to v3 endpoints lives in src/ahrefs_v3.py. A few
                            capabilities have NO v3 equivalent; they raise ConnectorError with
                            "unsupported" and the affected pillar/section shows "not available".
                            See docs/AHREFS_API.md for the full map.
  AHREFS_BACKEND=connector  An HTTP proxy that already speaks capability ids:
                            POST {CONNECTOR_URL}/invoke/<cap_id> {"secret_name": ..., "args": {...}}
                            -> {"status": "ok", "result": {...}}. This is what the app was built
                            on (Letaido workspace connectors). Every capability is available there.

Both backends raise ConnectorError on failure. Callers (scoring.Run.ah) retry up to 3 times and
stop early on auth / quota / invalid-argument errors, so the error text matters: keep
"unauthorized", "forbidden", "quota", "args_invalid", "unsupported" in messages.
"""
from __future__ import annotations

import json
import os

import requests

BACKEND = os.environ.get("AHREFS_BACKEND", "api_v3")
CONNECTOR_URL = os.environ.get("CONNECTOR_URL", "http://127.0.0.1:18081/connectors")
CAPS = CONNECTOR_URL


class ConnectorError(RuntimeError):
    pass


def invoke(cap_id: str, args: dict, *, secret: str = "", timeout: int = 90, full_payload: bool = True) -> dict:
    if BACKEND == "api_v3":
        from src import ahrefs_v3
        return ahrefs_v3.call(cap_id, args, timeout=timeout)
    return _invoke_connector(cap_id, args, secret=secret, timeout=timeout, full_payload=full_payload)


def _invoke_connector(cap_id, args, *, secret, timeout, full_payload):
    try:
        r = requests.post(f"{CONNECTOR_URL}/invoke/{cap_id}", json={"secret_name": secret, "args": args}, timeout=timeout)
    except requests.RequestException as e:
        raise ConnectorError(f"{cap_id}: request failed: {e}")
    try:
        d = r.json()
    except ValueError:
        raise ConnectorError(f"{cap_id}: non-JSON response (HTTP {r.status_code})")
    status = d.get("status")
    if status == "not_approved":
        raise ConnectorError(f"{cap_id}: not approved for this surface yet")
    if status and status != "ok":
        raise ConnectorError(str(d.get("error") or f"{cap_id}: status={status}"))
    result = d.get("result")
    if result is None:
        result = d if isinstance(d, dict) else {}
    # TRUNCATION GOTCHA: large connector results come back with `_truncated` and the real payload
    # written to `_full_payload_path`; the inline `records` are EMPTY. Not reading the file
    # silently returns 0 rows.
    if full_payload and isinstance(result, dict) and result.get("_full_payload_path"):
        try:
            with open(result["_full_payload_path"]) as f:
                return json.load(f)
        except OSError:
            pass
    return result


__all__ = ["invoke", "ConnectorError", "CAPS", "BACKEND"]
