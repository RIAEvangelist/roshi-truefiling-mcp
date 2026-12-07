"""TrueFiling docket sync engine & watch-rule alert dispatcher (Agent Board + Speech MCP)."""

from __future__ import annotations

import datetime as dt
import json
import secrets
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .auth import AccountStore
from .client import TrueFilingClient
from .config import COMPLETED_STATUSES, DEFAULT_CONFIG_DIR, URGENT_STATUSES, ensure_private_dir, tighten_file_permissions
from .policy import PolicyStore
from .roshi_ecosystem import notify_speech_daemon, publish_agent_board_event
from .vault import DocketVault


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

    def list_rules(self) -> list[WatchRule]:
        if not self.path.is_file():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                return [WatchRule(**r) for r in raw if isinstance(r, dict)]
        except Exception:
            pass
        return []

    def save_rules(self, rules: list[WatchRule]) -> None:
        ensure_private_dir(self.config_dir)
        self.path.write_text(json.dumps([asdict(r) for r in rules], indent=2) + "\n", encoding="utf-8")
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
    ) -> WatchRule:
        rules = self.list_rules()
        rule = WatchRule(
            rule_id=f"tfw_{secrets.token_hex(4)}",
            name=name.strip() or "TrueFiling Watch",
            case_number=case_number.strip(),
            statuses=list(statuses) if statuses is not None else ["Rejected", "Returned", "Returned for Correction", "Accepted", "Filed"],
            notify_agent_board=bool(notify_agent_board),
            notify_speech=bool(notify_speech),
            channel_name=channel_name.strip() or "announcements",
        )
        rules.append(rule)
        self.save_rules(rules)
        return rule

    def remove_rule(self, rule_id: str) -> bool:
        rules = self.list_rules()
        kept = [r for r in rules if r.rule_id != rule_id]
        if len(kept) == len(rules):
            return False
        self.save_rules(kept)
        return True

    def toggle_rule(self, rule_id: str, enabled: bool) -> WatchRule | None:
        rules = self.list_rules()
        found = None
        for r in rules:
            if r.rule_id == rule_id:
                r.enabled = bool(enabled)
                found = r
        if found:
            self.save_rules(rules)
        return found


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
