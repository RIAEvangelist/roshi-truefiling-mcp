"""TrueFiling docket sync engine & watch-rule alert dispatcher (Agent Board + Speech MCP)."""

from __future__ import annotations

import datetime as dt
import json
import secrets
import time
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from .auth import AccountStore
from .client import TrueFilingClient
from .config import COMPLETED_STATUSES, DEFAULT_CONFIG_DIR, URGENT_STATUSES, ensure_private_dir, tighten_file_permissions
from .policy import PolicyStore
from .roshi_ecosystem import notify_speech_daemon, publish_agent_board_event
from .vault import DocketVault
from .watch_delta import (
    atomic_write_json,
    build_filing_summary_tuple,
    build_probe_response,
    compute_item_delta_hash,
    default_delta_snapshot_path,
    diff_delta_snapshots,
    load_delta_snapshots,
    maybe_register_emissary_cadence,
    maybe_star_conversation,
    normalize_scalar,
    rollback_failed_snapshot_ids,
    save_delta_snapshots,
    should_unstar_for_rule,
)


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


@dataclass
class WatchRule:
    rule_id: str
    name: str
    enabled: bool = True
    case_number: str = ""
    statuses: list[str] = field(default_factory=lambda: ["Rejected", "Returned", "Returned for Correction", "Accepted", "Filed"])
    notify_agent_board: bool = True
    notify_speech: bool = True
    channel_name: str = "announcements"
    created_at: str = field(default_factory=_now_iso)
    cadence: dict[str, Any] = field(default_factory=dict)
    auto_star: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, item: dict[str, Any]) -> "WatchRule":
        data = dict(item)
        if "autoStar" in data and "auto_star" not in data:
            data["auto_star"] = data.pop("autoStar")
        else:
            data.pop("autoStar", None)
        known = {f.name for f in fields(cls)}
        filtered = {k: v for k, v in data.items() if k in known}
        if not isinstance(filtered.get("cadence"), dict):
            filtered["cadence"] = {}
        if not isinstance(filtered.get("auto_star"), dict):
            filtered["auto_star"] = {}
        return cls(**filtered)

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "name": self.name,
            "enabled": self.enabled,
            "case_number": self.case_number,
            "statuses": list(self.statuses),
            "notify_agent_board": self.notify_agent_board,
            "notify_speech": self.notify_speech,
            "channel_name": self.channel_name,
            "created_at": self.created_at,
            "cadence": dict(self.cadence) if isinstance(self.cadence, dict) else {},
            "autoStar": dict(self.auto_star) if isinstance(self.auto_star, dict) else {},
        }

    def matches(self, filing: dict[str, Any]) -> bool:
        if not self.enabled:
            return False
        if self.case_number:
            if self.case_number.lower() not in str(filing.get("case_number") or "").lower():
                return False
        if self.statuses:
            st = str(filing.get("status") or "").lower()
            if not any(s.lower() in st for s in self.statuses):
                return False
        return True


class WatchRuleStore:
    def __init__(self, config_dir: Path | None = None) -> None:
        self.config_dir = Path(config_dir or DEFAULT_CONFIG_DIR)
        self.path = self.config_dir / "watch_rules.json"
        self.last_auto_unstar: dict[str, Any] | None = None

    def list_rules(self) -> list[WatchRule]:
        if not self.path.is_file():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            rows = raw if isinstance(raw, list) else (raw.get("rules", []) if isinstance(raw, dict) else [])
            return [WatchRule.from_dict(r) for r in rows if isinstance(r, dict)]
        except Exception:
            pass
        return []

    def save_rules(self, rules: list[WatchRule]) -> None:
        ensure_private_dir(self.config_dir)
        atomic_write_json(self.path, [r.to_dict() for r in rules], indent=2, ensure_ascii=False, mode=0o600)
        tighten_file_permissions(self.path)

    def add_rule(
        self,
        *,
        name: str,
        case_number: str = "",
        statuses: list[str] | None = None,
        notify_agent_board: bool = True,
        notify_speech: bool = True,
        channel_name: str = "announcements",
        cadence: bool | dict[str, Any] = False,
        auto_star: bool | dict[str, Any] = False,
        conversation_id: str | None = None,
        account: str = "",
    ) -> WatchRule:
        rules = self.list_rules()
        clean_name = name.strip() or "TrueFiling Watch"
        clean_case = case_number.strip()
        cadence_meta: dict[str, Any] = {}
        if isinstance(cadence, dict) and cadence.get("registered") is not None and "requested" in cadence:
            cadence_meta = dict(cadence)
        elif cadence:
            cadence_meta = maybe_register_emissary_cadence(
                cadence,
                account=account,
                case_number=clean_case,
                rule_name=clean_name,
            )

        star_meta: dict[str, Any] = {}
        if isinstance(auto_star, dict):
            star_meta = dict(auto_star)
        elif auto_star:
            s_res = maybe_star_conversation(conversation_id, starred=True)
            star_meta = {
                "enabled": True,
                "conversationId": str(s_res.get("conversation_id") or conversation_id or ""),
                "status": str(s_res.get("status") or ""),
                "wasAlreadyStarred": bool(s_res.get("was_already_starred", False)),
                "autoStarred": bool(s_res.get("changed", False)),
            }

        rule = WatchRule(
            rule_id=f"tfw_{secrets.token_hex(4)}",
            name=clean_name,
            case_number=clean_case,
            statuses=list(statuses) if statuses is not None else ["Rejected", "Returned", "Returned for Correction", "Accepted", "Filed"],
            notify_agent_board=bool(notify_agent_board),
            notify_speech=bool(notify_speech),
            channel_name=channel_name.strip() or "announcements",
            cadence=cadence_meta,
            auto_star=star_meta,
        )
        rules.append(rule)
        self.save_rules(rules)
        return rule

    def remove_rule_with_meta(self, rule_id: str) -> dict[str, Any]:
        rules = self.list_rules()
        kept: list[WatchRule] = []
        removed: WatchRule | None = None
        for r in rules:
            if removed is None and r.rule_id == rule_id:
                removed = r
            else:
                kept.append(r)
        if removed is None:
            self.last_auto_unstar = None
            return {"removed": False, "rule_id": rule_id}
        unstar_cid = should_unstar_for_rule(kept, removed)
        self.save_rules(kept)
        unstar_res = maybe_star_conversation(unstar_cid, starred=False) if unstar_cid else None
        self.last_auto_unstar = unstar_res
        out: dict[str, Any] = {"removed": True, "rule_id": rule_id, "rule": removed.to_dict()}
        if unstar_res is not None:
            out["auto_unstar"] = unstar_res
        return out

    def remove_rule(self, rule_id: str) -> bool:
        return bool(self.remove_rule_with_meta(rule_id)["removed"])

    def toggle_rule(self, rule_id: str, enabled: bool) -> WatchRule | None:
        rules = self.list_rules()
        found: WatchRule | None = None
        unstar_cid = ""
        restar_cid = ""
        for r in rules:
            if r.rule_id == rule_id:
                r.enabled = bool(enabled)
                found = r
                if not r.enabled:
                    unstar_cid = should_unstar_for_rule(rules, r)
                else:
                    meta = r.auto_star if isinstance(r.auto_star, dict) else {}
                    if meta.get("enabled") and meta.get("conversationId"):
                        restar_cid = str(meta["conversationId"])
                break
        if found is None:
            return None
        self.save_rules(rules)
        if unstar_cid:
            u_res = maybe_star_conversation(unstar_cid, starred=False)
            self.last_auto_unstar = u_res
            if u_res.get("status") == "unstarred":
                found.auto_star["status"] = "unstarred"
                found.auto_star["autoStarred"] = False
            else:
                found.auto_star["lastUnstarStatus"] = str(u_res.get("status") or "")
            self.save_rules(rules)
        elif restar_cid:
            prior_status = str(
                (found.auto_star if isinstance(found.auto_star, dict) else {}).get("status") or ""
            )
            s_res = maybe_star_conversation(restar_cid, starred=True)
            if s_res.get("status") == "starred":
                found.auto_star["status"] = "starred"
                if prior_status != "starred" or s_res.get("changed"):
                    found.auto_star["wasAlreadyStarred"] = bool(s_res.get("was_already_starred", False))
                    found.auto_star["autoStarred"] = bool(s_res.get("changed", False))
                self.save_rules(rules)
        return found


def delta_probe_filings(
    *,
    store: AccountStore,
    vault: DocketVault,
    policy_store: PolicyStore,
    rule_store: WatchRuleStore,
    account: str = "",
    case_number: str = "",
    days_back: int = 180,
    show_connections: bool = True,
    force_all: bool = False,
    fetch_details_for_changed: bool = False,
    snapshot_path: Path | str | None = None,
    client: TrueFilingClient | None = None,
) -> dict[str, Any]:
    """Run a strictly read-only, cheap SHA-256 delta probe over TrueFiling filing summaries.

    Issues one lightweight `get_filing_history` call, hashes each filing's summary tuple,
    skips expensive `get_filing_details`, document downloads, and extras for unchanged filings,
    and returns an Emissary-compatible probe payload.
    """
    t0 = time.monotonic()
    policy = policy_store.load()
    alias = account or store.get_default_alias()
    prof = store.get_account(alias)
    policy.assert_allowed(account=prof.alias, portal=prof.portal_code)

    snap_path = (
        Path(snapshot_path)
        if snapshot_path
        else default_delta_snapshot_path(rule_store.config_dir, prof.alias, prof.portal_code)
    )
    prev_snaps = load_delta_snapshots(snap_path)
    errors: list[str] = []

    def _run_with_client(active_client: TrueFilingClient) -> dict[str, Any]:
        try:
            history = list(active_client.get_filing_history(days_back=days_back, show_connections=show_connections))
        except Exception as exc:
            return build_probe_response(
                account=prof.alias,
                portal=prof.portal_code,
                elapsed_seconds=time.monotonic() - t0,
                checked_ids=[],
                skipped_ids=[],
                changed_ids=[],
                unseen_incoming=[],
                unseen_ids=[],
                full_sweep=force_all,
                snapshot_path=snap_path,
                errors=[f"filing_history: {exc}"],
            )

        case_filter = case_number.strip().lower()
        allowed_items: list[dict[str, Any]] = []
        for item in history:
            fid = str(item.get("filing_id") or "")
            cnum = str(item.get("case_number") or "")
            if not fid:
                continue
            if case_filter and case_filter not in cnum.lower():
                continue
            if policy.is_ignored(
                account=prof.alias,
                portal=prof.portal_code,
                case_number=cnum,
                filing_id=fid,
            ):
                continue
            allowed_items.append(item)

        changed_items, skipped_items, next_snaps, meta = diff_delta_snapshots(
            prev_snaps,
            allowed_items,
            key_fn=lambda f: str(f.get("filing_id") or ""),
            hash_fn=lambda f: compute_item_delta_hash(build_filing_summary_tuple(f)),
            status_fn=lambda f: normalize_scalar(f.get("status")),
            updated_at_fn=lambda f: normalize_scalar(f.get("status_at") or f.get("submitted_at")),
            force_all=force_all,
        )

        unseen_incoming: list[dict[str, Any]] = []
        unseen_ids: list[str] = []
        failed_detail_ids: list[str] = []

        for item in changed_items:
            fid = str(item["_delta_id"])
            cnum = str(item.get("case_number") or "")
            status_now = str(item.get("status") or "")
            prev_status = str(item.get("_previous_status") or "")
            reason = str(item.get("_delta_reason") or "changed")
            updated_at = normalize_scalar(item.get("status_at") or item.get("submitted_at"))
            clerk_note = str(item.get("clerk_comments") or "")

            if fetch_details_for_changed:
                try:
                    cid = str(item.get("court_id") or "")
                    det = active_client.get_filing_details(cid, fid)
                    if det.get("filing"):
                        merged = {**item, **{k: v for k, v in det["filing"].items() if v}}
                        status_now = str(merged.get("status") or status_now)
                        clerk_note = str(merged.get("clerk_comments") or clerk_note)
                        for dk in ("_delta_id", "_delta_hash", "_delta_reason", "_previous_status"):
                            merged.pop(dk, None)
                        vault.upsert_filing(merged, account_alias=prof.alias, portal_code=prof.portal_code)
                except Exception as exc:
                    errors.append(f"details[{fid}]: {exc}")
                    failed_detail_ids.append(fid)

            summary = (
                f"TrueFiling {fid} ({item.get('document_title') or 'Filing'}, "
                f"Case {cnum or 'N/A'}): {prev_status or 'new'} -> {status_now or 'Submitted'}"
            )
            if clerk_note:
                summary += f". Clerk note: {clerk_note[:180]}"
            summary = policy.redact_text(summary)

            unseen_ids.append(fid)
            unseen_incoming.append(
                {
                    "item_id": fid,
                    "case_number": policy.redact_text(cnum),
                    "status": status_now,
                    "previous_status": prev_status,
                    "delta_reason": reason,
                    "updated_at": updated_at,
                    "summary": summary[:280],
                }
            )

        if failed_detail_ids:
            next_snaps = rollback_failed_snapshot_ids(prev_snaps, next_snaps, failed_detail_ids)
        save_delta_snapshots(snap_path, next_snaps, account=prof.alias, portal=prof.portal_code)

        return build_probe_response(
            account=prof.alias,
            portal=prof.portal_code,
            elapsed_seconds=time.monotonic() - t0,
            checked_ids=meta["checked_ids"],
            skipped_ids=meta["skipped_ids"],
            changed_ids=meta["changed_ids"],
            unseen_incoming=unseen_incoming,
            unseen_ids=unseen_ids,
            full_sweep=force_all,
            snapshot_path=snap_path,
            errors=errors,
        )

    if client is not None:
        return _run_with_client(client)
    with TrueFilingClient(store=store, alias=prof.alias) as managed:
        return _run_with_client(managed)


def sync_and_evaluate_watches(
    *,
    store: AccountStore,
    vault: DocketVault,
    policy_store: PolicyStore,
    rule_store: WatchRuleStore,
    account: str = "",
    days_back: int = 180,
    show_connections: bool = True,
    fetch_details: bool = True,
    download_stamped_docs: bool = True,
    download_originals: bool = False,
    sync_extras: bool = True,
) -> dict[str, Any]:
    """Full crash-safe TrueFiling docket sync + SHA-256 stamped-copy archival + watch-rule dispatch."""
    policy = policy_store.load()
    alias = account or store.get_default_alias()
    prof = store.get_account(alias)
    policy.assert_allowed(account=prof.alias, portal=prof.portal_code)

    synced_filings = 0
    changed_filings: list[dict[str, Any]] = []
    downloaded_docs = 0
    returned_count = 0
    draft_count = 0
    favorites_count = 0
    connections_count = 0
    payment_count = 0
    alerts: list[dict[str, Any]] = []
    errors: list[str] = []

    with TrueFilingClient(store=store, alias=prof.alias) as client:
        # 1. Filing & Bundle history
        history = client.get_filing_history(days_back=days_back, show_connections=show_connections)
        try:
            bundles = client.get_bundle_history(days_back=days_back, show_connections=show_connections)
            seen_ids = {f["filing_id"] for f in history}
            for b in bundles:
                if b["filing_id"] not in seen_ids:
                    history.append(b)
        except Exception as exc:
            errors.append(f"bundle_history: {exc}")

        for item in history:
            if policy.is_ignored(
                account=prof.alias,
                portal=prof.portal_code,
                case_number=item.get("case_number", ""),
                filing_id=item.get("filing_id", ""),
            ):
                continue
            res = vault.upsert_filing(item, account_alias=prof.alias, portal_code=prof.portal_code)
            synced_filings += 1
            if res["changed"]:
                changed_filings.append({**item, "previous_status": res["previous_status"]})

            fid = item["filing_id"]
            cid = item.get("court_id", "")
            tx_id = item.get("transaction_id", "")
            cnum = item.get("case_number", "")

            if fetch_details and (res["changed"] or item.get("is_returned")):
                try:
                    det = client.get_filing_details(cid, fid)
                    if det.get("filing"):
                        merged = {**item, **{k: v for k, v in det["filing"].items() if v}}
                        vault.upsert_filing(merged, account_alias=prof.alias, portal_code=prof.portal_code)
                    if det.get("service_recipients"):
                        vault.upsert_eserve_events(fid, det["service_recipients"])
                except Exception as exc:
                    errors.append(f"details[{fid}]: {exc}")

            if download_stamped_docs and (item.get("has_stamped_copy") or item.get("status") in COMPLETED_STATUSES):
                existing = vault.get_filing(fid)
                already = any(
                    d.get("category") == "file_stamped" and d.get("local_path") and Path(d["local_path"]).is_file()
                    for d in (existing or {}).get("documents", [])
                )
                if not already:
                    try:
                        dest = vault.filing_docs_dir(cnum, fid, "file_stamped")
                        dl = client.download_stamped_copy(fid, dest, court_id=cid, transaction_id=tx_id)
                        vault.upsert_document(
                            fid,
                            {
                                "doc_id": f"{fid}_stamped",
                                "category": "file_stamped",
                                "title": item.get("document_title") or "File-Stamped Copy",
                                "doc_status": item.get("status", ""),
                                **dl,
                            },
                        )
                        downloaded_docs += 1
                    except Exception as exc:
                        errors.append(f"stamped[{fid}]: {exc}")

            if download_originals:
                existing = vault.get_filing(fid)
                already_orig = any(
                    d.get("category") == "original" and d.get("local_path") and Path(d["local_path"]).is_file()
                    for d in (existing or {}).get("documents", [])
                )
                if not already_orig:
                    try:
                        dest = vault.filing_docs_dir(cnum, fid, "original")
                        dl = client.download_original_filing(fid, dest)
                        vault.upsert_document(
                            fid,
                            {
                                "doc_id": f"{fid}_original",
                                "category": "original",
                                "title": item.get("document_title") or "Original Filing",
                                "doc_status": item.get("status", ""),
                                **dl,
                            },
                        )
                        downloaded_docs += 1
                    except Exception as exc:
                        errors.append(f"original[{fid}]: {exc}")

        # 2. Returned bundles (always sync!)
        try:
            returned = client.get_returned_bundles()
            for rb in returned:
                if policy.is_ignored(account=prof.alias, portal=prof.portal_code, case_number=rb.get("case_number", "")):
                    continue
                vault.upsert_returned_bundle(rb, account_alias=prof.alias, portal_code=prof.portal_code)
                returned_count += 1
        except Exception as exc:
            errors.append(f"returned_bundles: {exc}")

        # 3. Extras (drafts, favorite cases, connections, masked payment accounts)
        if sync_extras:
            for label, fn in (
                ("drafts", lambda: vault.upsert_drafts(client.get_unsubmitted_drafts(days_back=days_back), account_alias=prof.alias, portal_code=prof.portal_code)),
                ("favorites", lambda: vault.upsert_favorite_cases(client.get_favorite_cases(), account_alias=prof.alias, portal_code=prof.portal_code)),
                ("connections", lambda: vault.upsert_connections(client.get_connections(), account_alias=prof.alias, portal_code=prof.portal_code)),
                ("payments", lambda: vault.upsert_payment_accounts(client.get_payment_accounts(), account_alias=prof.alias, portal_code=prof.portal_code)),
            ):
                try:
                    n = fn()
                    if label == "drafts":
                        draft_count = n
                    elif label == "favorites":
                        favorites_count = n
                    elif label == "connections":
                        connections_count = n
                    elif label == "payments":
                        payment_count = n
                except Exception as exc:
                    errors.append(f"{label}: {exc}")

    # 4. Evaluate watch rules & dispatch coalesced alerts
    rules = rule_store.list_rules()
    for ch in changed_filings:
        for rule in rules:
            if not rule.matches(ch):
                continue
            urgent = ch.get("status") in URGENT_STATUSES or bool(ch.get("is_returned"))
            prio = "urgent" if urgent else "normal"
            subject = f"TrueFiling [{ch.get('status')}] {ch.get('case_number') or ch.get('filing_id')}"
            summary = (
                f"Case {ch.get('case_number') or '(unknown)'} · {ch.get('court_name') or prof.portal_code} · "
                f"{ch.get('document_title') or ch.get('filing_id')} moved from "
                f"{ch.get('previous_status') or 'new'} to {ch.get('status')}."
            )
            if ch.get("clerk_comments"):
                summary += f" Clerk note: {ch['clerk_comments']}"
            summary = policy.redact_text(summary)
            dispatched: dict[str, Any] = {"rule_id": rule.rule_id, "filing_id": ch["filing_id"], "status": ch.get("status")}
            if rule.notify_agent_board:
                dispatched["agent_board"] = publish_agent_board_event(
                    subject=subject,
                    body=summary,
                    topic="truefiling.docket",
                    channel_name=rule.channel_name,
                    priority=prio,
                )
            if rule.notify_speech:
                dispatched["speech"] = notify_speech_daemon(summary, priority=prio)
            alerts.append(dispatched)

    return {
        "synced_at": _now_iso(),
        "account": prof.alias,
        "portal": prof.portal_code,
        "filings_synced": synced_filings,
        "status_changes": len(changed_filings),
        "returned_bundles": returned_count,
        "documents_downloaded": downloaded_docs,
        "drafts_synced": draft_count,
        "favorite_cases_synced": favorites_count,
        "connections_synced": connections_count,
        "payment_accounts_synced": payment_count,
        "alerts_dispatched": alerts,
        "errors": errors[:20],
        "vault_stats": vault.stats(),
    }
