"""Hosting security & Local-Only vs Opt-In Intranet tests for Roshi's TrueFiling MCP."""

from __future__ import annotations

import json
from pathlib import Path

from truefiling_mcp.hosting import (
    get_effective_bearer_token,
    get_hosting_info,
    handle_hosting_action,
    is_loopback_request,
    reveal_bearer_token,
    verify_bearer_token,
)


def test_hosting_defaults_strictly_local_only(tmp_path: Path):
    info = get_hosting_info(state_dir=tmp_path)
    assert info["mode"] == "local_only"
    assert info["canonical_url"] == "https://roshi.truefiling.local/"
    assert "bearer_token" not in info


def test_enable_rotate_disable_intranet(tmp_path: Path):
    en = handle_hosting_action("enable_intranet", state_dir=tmp_path, require_auth=True)
    assert en["mode"] == "intranet"
    assert en["token_configured"] is True
    tok1 = get_effective_bearer_token(state_dir=tmp_path)
    assert tok1.startswith("rsh_")
    assert tok1 not in json.dumps(en)
    assert verify_bearer_token(f"Bearer {tok1}", tok1) is True
    assert verify_bearer_token("Bearer wrong_token", tok1) is False

    rot = handle_hosting_action("rotate_token", state_dir=tmp_path)
    tok2 = get_effective_bearer_token(state_dir=tmp_path)
    assert tok2 != tok1
    assert tok2 not in json.dumps(rot)
    rev = reveal_bearer_token(state_dir=tmp_path)
    assert rev["bearer_token"] == tok2

    dis = handle_hosting_action("disable_intranet", state_dir=tmp_path)
    assert dis["mode"] == "local_only"


def test_loopback_proxy_spoof_rejected():
    assert is_loopback_request("127.0.0.1", {}) is True
    assert is_loopback_request("127.0.0.1", {"X-Forwarded-For": "192.168.1.44"}) is False
    assert is_loopback_request("10.0.0.12", {}) is False
