"""Zero-PII unit tests for TrueFiling cheap delta probing, Emissary cadence & auto_star."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import pytest

from truefiling_mcp import roshi_ecosystem as eco
from truefiling_mcp import server as mcp_server
from truefiling_mcp import watch_delta
from truefiling_mcp.auth import AccountStore
from truefiling_mcp.cli import build_parser
from truefiling_mcp.policy import PolicyStore
from truefiling_mcp.vault import DocketVault
from truefiling_mcp.watcher import WatchRuleStore, delta_probe_filings


class _FakeTrueFilingClient:
    def __init__(self, filings: list[dict[str, Any]], details_map: dict[str, dict[str, Any]] | None = None, *, fail_list: bool = False, fail_detail_ids: set[str] | None = None) -> None:
        self.filings = filings
        self.details_map = details_map or {}
        self.fail_list = fail_list
        self.fail_detail_ids = fail_detail_ids or set()
        self.list_calls = 0
        self.detail_calls: list[str] = []

    def get_filing_history(self, **kwargs: Any) -> list[dict[str, Any]]:
        self.list_calls += 1
        if self.fail_list:
            raise RuntimeError("truefiling timeout")
        return list(self.filings)

    def get_filing_details(self, court_id: str, filing_id: str) -> dict[str, Any]:
        self.detail_calls.append(filing_id)
        if filing_id in self.fail_detail_ids:
            raise RuntimeError("detail unavailable")
        return dict(self.details_map.get(filing_id) or {"filing": {"filing_id": filing_id, "status": "Accepted"}})


def test_delta_hash_determinism_and_diffing(tmp_path: Path) -> None:
    f1 = {
        "filing_id": "TF-2001",
        "status": "Submitted",
        "status_at": "2026-12-01  09:00 AM",
        "case_number": "26FL000123",
        "has_stamped_copy": False,
        "has_proof_of_service": False,
        "is_returned": False,
        "clerk_comments": "",
    }
    f1_ws = dict(f1, status_at="2026-12-01 09:00 AM")
    h1 = watch_delta.compute_item_delta_hash(watch_delta.build_filing_summary_tuple(f1))
    h1_ws = watch_delta.compute_item_delta_hash(watch_delta.build_filing_summary_tuple(f1_ws))
    assert h1 == h1_ws and len(h1) == 16

    changed, skipped, snaps, _ = watch_delta.diff_delta_snapshots(
        {"TF-OLD": {"hash": "1111222233334444", "status": "Filed"}},
        [f1],
        key_fn=lambda f: str(f["filing_id"]),
        hash_fn=lambda f: watch_delta.compute_item_delta_hash(watch_delta.build_filing_summary_tuple(f)),
    )
    assert [x["filing_id"] for x in changed] == ["TF-2001"]
    assert skipped == []
    assert "TF-OLD" in snaps

    changed2, skipped2, _, _ = watch_delta.diff_delta_snapshots(
        snaps,
        [f1_ws],
        key_fn=lambda f: str(f["filing_id"]),
        hash_fn=lambda f: watch_delta.compute_item_delta_hash(watch_delta.build_filing_summary_tuple(f)),
    )
    assert changed2 == []
    assert [x["filing_id"] for x in skipped2] == ["TF-2001"]

    # Clerk comment change triggers delta even without status change
    f1_note = dict(f1, clerk_comments="Missing bookmark on page 3")
    changed3, _, snaps3, _ = watch_delta.diff_delta_snapshots(
        snaps,
        [f1_note],
        key_fn=lambda f: str(f["filing_id"]),
        hash_fn=lambda f: watch_delta.compute_item_delta_hash(watch_delta.build_filing_summary_tuple(f)),
    )
    assert [x["filing_id"] for x in changed3] == ["TF-2001"]
    assert watch_delta.rollback_failed_snapshot_ids(snaps, snaps3, ["TF-2001"])["TF-2001"]["hash"] == h1

    snap_file = tmp_path / "snaps.json"
    watch_delta.save_delta_snapshots(snap_file, snaps, account="default", portal="truefiling")
    assert watch_delta.load_delta_snapshots(snap_file) == snaps


def test_delta_probe_skips_unchanged_redacts_and_rolls_back(tmp_path: Path) -> None:
    cfg = tmp_path / "state"
    store = AccountStore(config_dir=cfg)
    store.save_credentials("default", "jane.doe@example.com", "SyntheticPass!1", portal="california")
    vault = DocketVault(vault_dir=tmp_path / "vault", exports_dir=tmp_path / "exports")
    pol_store = PolicyStore(config_dir=cfg)
    pol = pol_store.load()
    pol.ignored_case_numbers.append("26FL999999")
    pol_store.save(pol, from_cli=True)
    rule_store = WatchRuleStore(config_dir=cfg)

    filings = [
        {"filing_id": "TF-2001", "court_id": "ca-6dca", "case_number": "26FL000123", "document_title": "Opening Brief", "status": "Submitted", "status_at": "2026-12-01T08:00:00Z"},
        {"filing_id": "TF-2002", "court_id": "ca-6dca", "case_number": "26FL999999", "document_title": "Sealed Motion", "status": "Submitted", "status_at": "2026-12-01T08:00:00Z"},
    ]
    client = _FakeTrueFilingClient(filings)
    r1 = delta_probe_filings(store=store, vault=vault, policy_store=pol_store, rule_store=rule_store, client=client)
    assert r1["status"] == "ok"
    assert r1["checked_items"] == ["TF-2001"]
    assert r1["changed_items"] == ["TF-2001"]
    assert r1["unseen_ids"] == ["TF-2001"]
    assert r1["any_changed"] is True and r1["new_activity"] is True
    assert client.detail_calls == []
    assert "26FL999999" not in json.dumps(r1)

    r2 = delta_probe_filings(store=store, vault=vault, policy_store=pol_store, rule_store=rule_store, client=client)
    assert r2["skipped_items"] == ["TF-2001"]
    assert r2["changed_items"] == []
    assert r2["any_changed"] is False and r2["new_activity"] is False
    assert client.detail_calls == []

    # Rollback on detail fetch failure
    filings[0] = dict(filings[0], status="Returned for Correction", status_at="2026-12-01T11:00:00Z")
    c_fail = _FakeTrueFilingClient(filings, fail_detail_ids={"TF-2001"})
    r3 = delta_probe_filings(
        store=store, vault=vault, policy_store=pol_store, rule_store=rule_store,
        fetch_details_for_changed=True, client=c_fail,
    )
    assert r3["status"] == "partial" and len(r3["errors"]) == 1

    c_ok = _FakeTrueFilingClient(
        filings,
        details_map={"TF-2001": {"filing": {"filing_id": "TF-2001", "status": "Returned for Correction", "clerk_comments": "Jane Doe SSN 123-45-6789"}}},
    )
    r4 = delta_probe_filings(
        store=store, vault=vault, policy_store=pol_store, rule_store=rule_store,
        fetch_details_for_changed=True, client=c_ok,
    )
    assert r4["status"] == "ok" and r4["changed_items"] == ["TF-2001"]
    assert "123-45-6789" not in r4["unseen_incoming"][0]["summary"]
    assert "[REDACTED-SSN]" in r4["unseen_incoming"][0]["summary"]

    err_res = delta_probe_filings(
        store=store, vault=vault, policy_store=pol_store, rule_store=rule_store,
        client=_FakeTrueFilingClient([], fail_list=True),
    )
    assert err_res["status"] == "error" and err_res["errors"]


def test_emissary_registration_online_and_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    assert eco.EMISSARY_URL == "https://roshi.emissary.local"
    assert eco._INTERNAL_FALLBACK_PORTS["roshi.emissary.local"] == 8810
    assert eco.CANONICAL_HOSTNAMES["roshi-emissary-mcp"] == "roshi.emissary.local"

    monkeypatch.setattr(eco, "is_emissary_running", lambda: False)
    off = eco.register_emissary_cadence_channel(channel="truefiling", label="TrueFiling Test")
    assert off["registered"] is False and off["emissary_online"] is False and off["opted_out_ok"] is True

    captured: list[dict[str, Any]] = []

    def fake_http(method: str, url: str, payload: dict[str, Any] | None = None, timeout: float = 0.6) -> dict[str, Any]:
        if url.endswith("/api/v1/health"):
            return {"status": "ok"}
        captured.append({"method": method, "url": url, "payload": payload})
        return {"status": "configured", "channel": payload["channel"], "emancipated_agent": True, "polling_allowed": True}

    monkeypatch.setattr(eco, "_http_json", fake_http)
    monkeypatch.setattr(eco, "is_emissary_running", lambda: True)
    reg = watch_delta.maybe_register_emissary_cadence(True, account="default", case_number="26FL000123", rule_name="Appeal Watch")
    assert reg["requested"] is True and reg["registered"] is True
    assert reg["baseline_seconds"] == watch_delta.DEFAULT_COURT_BASELINE_SECONDS
    assert reg["probe_command"][1:5] == ["-m", "truefiling_mcp.cli", "watch", "probe"]
    assert captured[0]["payload"]["channel"] == "truefiling"


def test_auto_star_refcount_and_legacy_list_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "state"
    cfg.mkdir(parents=True)
    # Legacy list-format watch_rules.json
    (cfg / "watch_rules.json").write_text(
        json.dumps([{"rule_id": "tfw_legacy", "name": "Legacy TF", "enabled": True}]),
        encoding="utf-8",
    )
    store = WatchRuleStore(config_dir=cfg)
    loaded = store.list_rules()
    assert len(loaded) == 1 and loaded[0].rule_id == "tfw_legacy"
    assert loaded[0].cadence == {} and loaded[0].auto_star == {}

    star_events: list[tuple[str, bool]] = []
    pre_starred = {"conv-pre": True, "conv-shared": False}

    def fake_star(cid: str | None = None, *, starred: bool = True, **_: Any) -> dict[str, Any]:
        assert cid
        star_events.append((cid, starred))
        if starred:
            was = pre_starred.get(cid, False)
            pre_starred[cid] = True
            return {"status": "starred", "conversation_id": cid, "was_already_starred": was, "changed": not was}
        pre_starred[cid] = False
        return {"status": "unstarred", "conversation_id": cid, "changed": True}

    monkeypatch.setattr("truefiling_mcp.watcher.maybe_star_conversation", fake_star)
    monkeypatch.setattr("truefiling_mcp.watcher.maybe_register_emissary_cadence", lambda *a, **k: {"requested": True, "registered": False})

    r_pre = store.add_rule(name="PreStar", auto_star=True, conversation_id="conv-pre")
    assert r_pre.auto_star["wasAlreadyStarred"] is True and r_pre.auto_star["autoStarred"] is False
    store.toggle_rule(r_pre.rule_id, False)
    assert store.remove_rule(r_pre.rule_id) is True
    assert ("conv-pre", False) not in star_events

    r_a = store.add_rule(name="Rule A", auto_star=True, conversation_id="conv-shared", cadence=True)
    r_b = store.add_rule(name="Rule B", auto_star=True, conversation_id="conv-shared")
    raw = json.loads((cfg / "watch_rules.json").read_text(encoding="utf-8"))
    for row in raw:
        if row["rule_id"] in (r_a.rule_id, r_b.rule_id):
            row["autoStar"]["wasAlreadyStarred"] = False
            row["autoStar"]["autoStarred"] = True
    (cfg / "watch_rules.json").write_text(json.dumps(raw), encoding="utf-8")

    store.toggle_rule(r_a.rule_id, False)
    assert ("conv-shared", False) not in star_events

    store.toggle_rule(r_b.rule_id, False)
    assert ("conv-shared", False) in star_events
    reloaded = {r.rule_id: r for r in store.list_rules()}
    assert reloaded[r_b.rule_id].auto_star["status"] == "unstarred"
    assert reloaded[r_b.rule_id].auto_star["autoStarred"] is False

    store.toggle_rule(r_b.rule_id, True)
    reloaded2 = {r.rule_id: r for r in store.list_rules()}
    assert reloaded2[r_b.rule_id].auto_star["status"] == "starred"
    assert reloaded2[r_b.rule_id].auto_star["autoStarred"] is True

    meta = store.remove_rule_with_meta(r_b.rule_id)
    assert meta["removed"] is True and meta["auto_unstar"]["status"] == "unstarred"


def test_mcp_signature_and_cli_parsing() -> None:
    sig = inspect.signature(mcp_server.manage_watch_rules)
    for param in ("cadence", "auto_star", "conversation_id", "force_all", "fetch_details_for_changed"):
        assert param in sig.parameters

    parser = build_parser()
    ns_probe = parser.parse_args(["watch", "probe", "--account", "default", "--case", "26FL000123", "--days-back", "90", "--force-all"])
    assert ns_probe.cmd == "watch" and ns_probe.watch_action == "probe" and ns_probe.days_back == 90
    assert parser.parse_args(["watch", "list"]).watch_action == "list"
    assert parser.parse_args(["watch", "toggle", "tfw_1", "--disable"]).disable is True
    assert parser.parse_args(["watch", "delete", "tfw_1"]).rule_id == "tfw_1"
