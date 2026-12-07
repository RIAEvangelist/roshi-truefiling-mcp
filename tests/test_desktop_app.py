"""Desktop PWA status & origin-guard tests for Roshi's TrueFiling MCP."""

from __future__ import annotations

from pathlib import Path

from truefiling_mcp.desktop_app import dismiss_app_install_prompt, get_app_status


def test_app_install_status_and_dismiss(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("TRUEFILING_MCP_CONFIG_DIR", str(tmp_path / "state"))
    st = get_app_status(state_dir=tmp_path / "state")
    assert st["canonical_url"] == "https://roshi.truefiling.local/"
    res = dismiss_app_install_prompt(state_dir=tmp_path / "state")
    assert res["dismissed"] is True
