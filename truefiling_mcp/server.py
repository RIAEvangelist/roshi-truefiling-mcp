"""Roshi's TrueFiling MCP Server (FastMCP / MCP 2.x stdio).

Provides programmatic multi-portal ImageSoft TrueFiling 3.0 (`tf3.truefiling.com`,
`mifile.courts.michigan.gov`, and custom TrueFiling 3.0 deployments) court eFiling, eService,
Register of Actions, returned-bundle refiling, clerk rejection monitoring, SHA-256 file-stamped
conformed-copy vaulting, local GPU/CPU-capped PDF-to-Markdown OCR, calibrated local Decisions
search, and Roshi/TWiN ecosystem integration for Hermes, OpenClaw, Antigravity, Claude Code,
Codex, VS Code, and any MCP client.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer as _MCPServer
except ImportError:  # pragma: no cover - compatibility with mcp 1.x
    from mcp.server.fastmcp import FastMCP as _MCPServer

from . import CANONICAL_HOSTNAME, CANONICAL_URL, DEFAULT_DASHBOARD_PORT, SERVICE_ID, SERVICE_NAME, __version__
from .auth import AccountStore, detect_system_browser_channel
from .client import TrueFilingClient
from .config import (
    DEFAULT_EXPORTS_DIR,
    DEFAULT_PORTAL_CODE,
    TRUEFILING_PORTALS,
    get_shared_dir,
    resolve_portal,
)
from .converter import (
    ConversionConfig,
    convert_pdf_to_markdown,
    converter_doctor,
    download_and_convert_vault_documents,
    verify_vault_markdown,
)
from .crypto import active_crypto_backend
from .dashboard import get_dashboard_singleton
from .decisions import decisions_search_documents as _decisions_search_impl
from .decisions import discover_local_decision_models
from .desktop_app import open_dashboard_window
from .heartbeat import get_heartbeat_singleton, load_heartbeat_config, save_heartbeat_config
from .hosting import default_state_dir as hosting_state_dir, handle_hosting_action
from .policy import PolicyStore
from .process_identity import apply_current_process_identity
from .roshi_ecosystem import ecosystem_status, self_heal_registration_async
from .setup_window import get_desktop_session_info, open_setup_window
from .vault import DocketVault
from .watcher import WatchRuleStore, delta_probe_filings, sync_and_evaluate_watches
from .wizard import TrueFilingBundleWizard

mcp = _MCPServer(
    SERVICE_ID,
    instructions=(
        "Roshi's TrueFiling MCP manages multi-portal ImageSoft TrueFiling 3.0 court eFiling, eService, "
        "Register of Actions, returned-bundle refiling, clerk rejection monitoring, local court "
        "PDF-to-Markdown OCR, calibrated local Decisions search, and a SHA-256 file-stamped conformed-copy "
        "vault. Always preview filing bundles with mode='dry_run' or mode='save_draft' unless the user "
        "explicitly confirmed live submission (mode='submit', dry_run=False, confirm_submit=True). "
        "Never expose passwords, cookies, or raw payment numbers, and never bypass Cloudflare Turnstile."
    ),
)


def _stores() -> tuple[AccountStore, DocketVault, PolicyStore, WatchRuleStore, TrueFilingBundleWizard]:
    store = AccountStore()
    vault = DocketVault()
    policy = PolicyStore(store.config_dir)
    rules = WatchRuleStore(store.config_dir)
    wizard = TrueFilingBundleWizard(store=store, policy_store=policy, vault_dir=vault.vault_dir)
    return store, vault, policy, rules, wizard


# --- 1. Diagnostics, Portals & Account Management ---


@mcp.tool()
def truefiling_doctor() -> dict[str, Any]:
    """Run full diagnostics across TrueFiling portals, accounts, browser detection, DPAPI encryption, OCR, vault, policy, heartbeat, dashboard & Roshi ecosystem."""
    store, vault, policy_store, rule_store, _ = _stores()
    channel, browser_exe = detect_system_browser_channel()
    playwright_ok = True
    try:
        import playwright  # noqa: F401
    except ImportError:
        playwright_ok = False
    dash = get_dashboard_singleton()
    return {
        "service": SERVICE_ID,
        "name": SERVICE_NAME,
        "version": __version__,
        "canonical_hostname": CANONICAL_HOSTNAME,
        "dashboard_url": f"{CANONICAL_URL}/",
        "default_port": DEFAULT_DASHBOARD_PORT,
        "supported_portal_count": len(TRUEFILING_PORTALS),
        "default_portal": DEFAULT_PORTAL_CODE,
        "shared_dir": str(get_shared_dir()),
        "config_dir": str(store.config_dir),
        "vault_dir": str(vault.vault_dir),
        "exports_dir": str(DEFAULT_EXPORTS_DIR),
        "crypto_backend": active_crypto_backend(),
        "desktop_session": get_desktop_session_info(),
        "playwright_installed": playwright_ok,
        "system_browser": {"channel": channel, "executable": browser_exe or ""},
        "converter": converter_doctor(),
        "decision_models": discover_local_decision_models(),
        "accounts": [a.safe_dict() for a in store.list_accounts()],
        "default_account": store.get_default_alias(),
        "vault_stats": vault.stats(),
        "watch_rule_count": len(rule_store.list_rules()),
        "policy": policy_store.load().to_dict(),
        "heartbeat": get_heartbeat_singleton().status(),
        "dashboard": dash.status(),
        "ecosystem": ecosystem_status(),
    }


@mcp.tool()
def list_portals() -> dict[str, Any]:
    """List built-in ImageSoft TrueFiling 3.0 portal presets (CA Appellate/Supreme, MiFILE, GA, OH, plus custom URL support)."""
    return {
        "default_portal": DEFAULT_PORTAL_CODE,
        "count": len(TRUEFILING_PORTALS),
        "portals": [p.to_dict() for p in TRUEFILING_PORTALS.values()],
        "custom_url_note": "You can also pass any custom TrueFiling 3.0 URL like 'https://tf3.truefiling.com' or 'https://mifile.courts.michigan.gov' as `portal_url`.",
    }


@mcp.tool()
def list_accounts() -> dict[str, Any]:
    """List all configured TrueFiling accounts (safe metadata only — zero passwords or cookies)."""
    store, _, _, _, _ = _stores()
    return {
        "default_account": store.get_default_alias(),
        "accounts": [a.safe_dict() for a in store.list_accounts()],
    }


@mcp.tool()
def add_account(
    account: str = "default",
    portal: str = DEFAULT_PORTAL_CODE,
    portal_url: str = "",
    email: str = "",
    password: str = "",
    mode: str = "live",
    verify_login: bool = True,
    headless: bool = False,
    set_as_default: bool = True,
) -> dict[str, Any]:
    """Add a TrueFiling account for any portal (`truefiling`, `california`, `michigan`/`mifile`, `georgia`, `ohio`, or custom URL)."""
    store, _, _, _, _ = _stores()
    preset = resolve_portal(portal, portal_url)
    mode_l = (mode or "live").strip().lower()
    if mode_l == "auto":
        mode_l = "credentials" if (email and password) else "live"

    result: dict[str, Any] = {"mode": mode_l, "portal": preset.to_dict()}
    if mode_l == "credentials":
        if not email or not password:
            raise ValueError("Both email and password are required for mode='credentials'.")
        prof = store.save_credentials(account, email, password, portal=preset.code, portal_url=portal_url)
        result["credentials_stored"] = True
        result["crypto_scheme"] = prof.crypto_scheme
        if set_as_default:
            store.set_default_alias(prof.alias)
        if verify_login:
            result["login"] = store.login_via_browser(
                prof.alias,
                mode="dedicated",
                headless=headless,
                use_stored_credentials=True,
            )
        result["account"] = store.get_account(prof.alias).safe_dict()
        return result

    prof = store.get_or_create_account(account, portal=preset.code, portal_url=portal_url)
    if email:
        prof.email = email.strip()
        store.save_account(prof)
    if set_as_default:
        store.set_default_alias(prof.alias)
    if verify_login:
        result["login"] = store.login_via_browser(
            prof.alias,
            mode="dedicated" if mode_l == "dedicated" else "live",
            headless=headless,
            use_stored_credentials=False,
        )
    result["account"] = store.get_account(prof.alias).safe_dict()
    return result


@mcp.tool()
def remove_account(account: str, confirm_delete: bool = False) -> dict[str, Any]:
    """Remove a configured TrueFiling account's local credentials/profile (never deletes vaulted court PDFs)."""
    if not confirm_delete:
        return {"removed": False, "confirm_required": True, "message": "Pass confirm_delete=True to remove local account credentials."}
    store, _, _, _, _ = _stores()
    return {"removed": store.remove_account(account), "account": account}


@mcp.tool()
def set_default_account(account: str) -> dict[str, Any]:
    """Set the default TrueFiling account alias."""
    store, _, _, _, _ = _stores()
    prof = store.get_account(account)
    store.set_default_alias(prof.alias)
    return {"default_account": prof.alias, "account": prof.safe_dict()}


@mcp.tool()
def store_credentials(
    account: str = "default",
    email: str = "",
    password: str = "",
    portal: str = DEFAULT_PORTAL_CODE,
    portal_url: str = "",
    verify_login: bool = False,
) -> dict[str, Any]:
    """Store encrypted TrueFiling credentials locally (Windows DPAPI / POSIX 0600 vault; never logged)."""
    return add_account(
        account=account,
        portal=portal,
        portal_url=portal_url,
        email=email,
        password=password,
        mode="credentials",
        verify_login=verify_login,
    )


@mcp.tool()
def connect_account(
    account: str = "default",
    portal: str = "",
    portal_url: str = "",
    mode: str = "live",
    browser_id: str = "",
    cookie_header: str = "",
    timeout_seconds: int = 240,
) -> dict[str, Any]:
    """Connect or refresh a TrueFiling account using TWiN's Bridge / live Chrome profile (`mode='live'`), dedicated profile (`mode='dedicated'`), or imported Cookie header (`mode='cookies'`)."""
    store, _, _, _, _ = _stores()
    mode_l = (mode or "live").strip().lower()
    if mode_l == "cookies":
        if not cookie_header.strip():
            raise ValueError("`cookie_header` is required when mode='cookies'.")
        prof = store.import_cookie_header(account, cookie_header, portal=portal, portal_url=portal_url)
        with TrueFilingClient(store=store, alias=prof.alias, auto_refresh=False) as client:
            verified = client.verify_session()
        if not verified.get("authenticated"):
            store.remove_account(prof.alias)
            return {"mode": "cookies", "authenticated": False, "verified": verified, "error": "Imported cookies returned Unauthorized; account not saved."}
        return {"mode": "cookies", "authenticated": True, "verified": verified, "account": store.get_account(prof.alias).safe_dict()}
    return store.login_via_browser(
        account,
        portal=portal,
        portal_url=portal_url,
        browser_id=browser_id,
        mode="dedicated" if mode_l == "dedicated" else "live",
        headless=False,
        use_stored_credentials=bool(mode_l == "credentials"),
        timeout_seconds=timeout_seconds,
    )


@mcp.tool()
def open_account_setup(account: str = "default", portal: str = DEFAULT_PORTAL_CODE) -> dict[str, Any]:
    """Open the local TrueFiling Account Access Setup UI so the user can connect privately outside AI chat."""
    return open_setup_window(account=account, portal=portal)


# --- 2. Docket Monitoring, Filings, Returned Bundles & Conformed Vault ---


@mcp.tool()
def sync_docket(
    account: str = "",
    days_back: int = 180,
    show_connections: bool = True,
    fetch_details: bool = True,
    download_stamped_docs: bool = True,
    download_originals: bool = False,
    sync_extras: bool = True,
) -> dict[str, Any]:
    """Sync TrueFiling filings, bundles, returned bundles, clerk comments, drafts, favorite cases, connections, masked payment accounts & SHA-256 file-stamped copies."""
    store, vault, policy_store, rule_store, _ = _stores()
    get_heartbeat_singleton().record_activity()
    return sync_and_evaluate_watches(
        store=store,
        vault=vault,
        policy_store=policy_store,
        rule_store=rule_store,
        account=account,
        days_back=days_back,
        show_connections=show_connections,
        fetch_details=fetch_details,
        download_stamped_docs=download_stamped_docs,
        download_originals=download_originals,
        sync_extras=sync_extras,
    )


@mcp.tool()
def list_filings(
    account: str = "",
    portal: str = "",
    case_number: str = "",
    status: str = "",
    urgent_only: bool = False,
    limit: int = 50,
) -> dict[str, Any]:
    """List vaulted TrueFiling filings & bundles, filterable by account, portal, case number, status, or urgent/returned."""
    _, vault, policy_store, _, _ = _stores()
    policy = policy_store.load()
    rows = vault.list_filings(
        account_alias=account,
        portal_code=portal,
        case_number=case_number,
        status=status,
        urgent_only=urgent_only,
        limit=limit,
    )
    filtered = [
        policy.redact_obj(r)
        for r in rows
        if not policy.is_ignored(
            account=r.get("account_alias", ""),
            portal=r.get("portal_code", ""),
            case_number=r.get("case_number", ""),
            filing_id=r.get("filing_id", ""),
        )
    ]
    return {"count": len(filtered), "filings": filtered}


@mcp.tool()
def get_filing_details(
    filing_id: str,
    court_id: str = "",
    account: str = "",
    refresh_live: bool = False,
) -> dict[str, Any]:
    """Get full details, clerk comments, status history, eService events & vaulted SHA-256 documents for a TrueFiling filing."""
    store, vault, policy_store, _, _ = _stores()
    policy = policy_store.load()
    policy.assert_allowed(account=account, filing_id=filing_id)

    if refresh_live:
        alias = account or store.get_default_alias()
        prof = store.get_account(alias)
        with TrueFilingClient(store=store, alias=prof.alias) as client:
            det = client.get_filing_details(court_id, filing_id)
            if det.get("filing"):
                vault.upsert_filing(det["filing"], account_alias=prof.alias, portal_code=prof.portal_code)
            if det.get("service_recipients"):
                vault.upsert_eserve_events(filing_id, det["service_recipients"])

    rec = vault.get_filing(filing_id)
    if not rec:
        return {"found": False, "filing_id": filing_id}
    policy.assert_allowed(
        account=rec.get("account_alias", ""),
        portal=rec.get("portal_code", ""),
        case_number=rec.get("case_number", ""),
        filing_id=filing_id,
    )
    return {"found": True, "filing": policy.redact_obj(rec)}


@mcp.tool()
def list_returned_bundles(account: str = "", refresh_live: bool = False) -> dict[str, Any]:
    """List clerk-returned bundles awaiting correction & reassembly (`GET /Bundle/GetReturnedBundlesForUser`)."""
    store, vault, policy_store, _, _ = _stores()
    policy = policy_store.load()
    if refresh_live:
        alias = account or store.get_default_alias()
        prof = store.get_account(alias)
        with TrueFilingClient(store=store, alias=prof.alias) as client:
            for rb in client.get_returned_bundles():
                if not policy.is_ignored(account=prof.alias, portal=prof.portal_code, case_number=rb.get("case_number", "")):
                    vault.upsert_returned_bundle(rb, account_alias=prof.alias, portal_code=prof.portal_code)
    rows = vault.list_returned_bundles(account_alias=account)
    filtered = [policy.redact_obj(r) for r in rows if not policy.is_ignored(case_number=r.get("case_number", ""))]
    return {"count": len(filtered), "returned_bundles": filtered}


@mcp.tool()
def inspect_returned_bundle(returned_bundle_id: str, account: str = "") -> dict[str, Any]:
    """Fetch the live reassembly structure and clerk return details for a returned TrueFiling bundle."""
    _, _, _, _, wizard = _stores()
    return wizard.inspect_returned_bundle(returned_bundle_id, account=account)


@mcp.tool()
def search_docket(query: str, limit: int = 25) -> dict[str, Any]:
    """Full-text FTS5 search across vaulted TrueFiling filings, case numbers, document titles & clerk comments."""
    _, vault, policy_store, _, _ = _stores()
    policy = policy_store.load()
    rows = vault.search_docket(query, limit=limit)
    filtered = [
        policy.redact_obj(r)
        for r in rows
        if not policy.is_ignored(
            account=r.get("account_alias", ""),
            portal=r.get("portal_code", ""),
            case_number=r.get("case_number", ""),
            filing_id=r.get("filing_id", ""),
        )
    ]
    return {"query": query, "count": len(filtered), "results": filtered}


@mcp.tool()
def search_stamped_copies(
    account: str = "",
    case_number: str = "",
    start_date: str = "",
    end_date: str = "",
    include_connections: bool = True,
) -> dict[str, Any]:
    """Query TrueFiling's live Stamped Copy Search (`/filing/StampedCopySearch*`) by case number or date window."""
    store, _, policy_store, _, _ = _stores()
    policy = policy_store.load()
    alias = account or store.get_default_alias()
    prof = store.get_account(alias)
    policy.assert_allowed(account=prof.alias, portal=prof.portal_code, case_number=case_number)
    with TrueFilingClient(store=store, alias=prof.alias) as client:
        rows = client.search_stamped_copies(
            case_number=case_number,
            start_date=start_date,
            end_date=end_date,
            include_connections=include_connections,
        )
    return {"count": len(rows), "stamped_copies": policy.redact_obj(rows)}


@mcp.tool()
def download_filing_documents(
    filing_id: str,
    account: str = "",
    court_id: str = "",
    transaction_id: str = "",
    case_number: str = "",
    include_original: bool = False,
    include_receipt: bool = False,
) -> dict[str, Any]:
    """Download and SHA-256 verify file-stamped copies (and optionally original PDFs & payment receipts) into the local vault."""
    store, vault, policy_store, _, _ = _stores()
    policy = policy_store.load()
    alias = account or store.get_default_alias()
    prof = store.get_account(alias)
    existing = vault.get_filing(filing_id) or {}
    cnum = case_number or str(existing.get("case_number") or "")
    cid = court_id or str(existing.get("court_id") or "")
    tx_id = transaction_id or str(existing.get("transaction_id") or "")
    policy.assert_allowed(account=prof.alias, portal=prof.portal_code, case_number=cnum, filing_id=filing_id)

    downloaded: list[dict[str, Any]] = []
    errors: list[str] = []
    with TrueFilingClient(store=store, alias=prof.alias) as client:
        try:
            dest = vault.filing_docs_dir(cnum, filing_id, "file_stamped")
            dl = client.download_stamped_copy(filing_id, dest, court_id=cid, transaction_id=tx_id)
            vault.upsert_document(filing_id, {"doc_id": f"{filing_id}_stamped", "category": "file_stamped", **dl})
            downloaded.append({"category": "file_stamped", **dl})
        except Exception as exc:
            errors.append(f"file_stamped: {exc}")

        if include_original:
            try:
                dest = vault.filing_docs_dir(cnum, filing_id, "original")
                dl = client.download_original_filing(filing_id, dest)
                vault.upsert_document(filing_id, {"doc_id": f"{filing_id}_original", "category": "original", **dl})
                downloaded.append({"category": "original", **dl})
            except Exception as exc:
                errors.append(f"original: {exc}")

        if include_receipt and cid:
            try:
                dest = vault.filing_docs_dir(cnum, filing_id, "receipt")
                dl = client.download_payment_receipt(cid, filing_id, dest, transaction_id=tx_id)
                vault.upsert_document(filing_id, {"doc_id": f"{filing_id}_receipt", "category": "receipt", **dl})
                downloaded.append({"category": "receipt", **dl})
            except Exception as exc:
                errors.append(f"receipt: {exc}")

    return {"filing_id": filing_id, "downloaded": downloaded, "errors": errors}


@mcp.tool()
def export_docket(fmt: str = "markdown", case_number: str = "") -> dict[str, Any]:
    """Export vaulted TrueFiling filings to Markdown, CSV, or JSON under `<TWiN/Roshi-MCP>/truefiling/exports/`."""
    _, vault, _, _, _ = _stores()
    return vault.export_docket(fmt=fmt, case_number=case_number)


# --- 3. Courts, Cases, Register of Actions, Connections, Recipients & Billing ---


@mcp.tool()
def list_courts(account: str = "", available_only: bool = True, query: str = "") -> dict[str, Any]:
    """List participating TrueFiling courts for the active portal (`GET /allavailablecourts` or `/allcourts`)."""
    store, _, _, _, _ = _stores()
    alias = account or store.get_default_alias()
    with TrueFilingClient(store=store, alias=alias) as client:
        courts = client.list_courts(available_only=available_only)
    if query.strip():
        ql = query.strip().lower()
        courts = [c for c in courts if ql in (c.get("name", "") + " " + c.get("description", "") + " " + c.get("state", "")).lower()]
    return {"count": len(courts), "courts": [{k: v for k, v in c.items() if k != "raw"} for c in courts]}


@mcp.tool()
def lookup_court_filing_rules(court_id: str, account: str = "") -> dict[str, Any]:
    """Query live TrueFiling court policies, service types, case types, and custom court clerk messages."""
    store, _, _, _, _ = _stores()
    alias = account or store.get_default_alias()
    with TrueFilingClient(store=store, alias=alias) as client:
        return client.get_court_info(court_id)


@mcp.tool()
def search_court_cases(
    court_id: str,
    case_number: str = "",
    party_name: str = "",
    query: str = "",
    account: str = "",
) -> dict[str, Any]:
    """Search live court cases in TrueFiling (`POST /searchCases`)."""
    store, _, policy_store, _, _ = _stores()
    policy = policy_store.load()
    policy.assert_allowed(account=account, case_number=case_number)
    alias = account or store.get_default_alias()
    with TrueFilingClient(store=store, alias=alias) as client:
        cases = client.search_cases(court_id=court_id, case_number=case_number, party_name=party_name, query=query)
    return {"count": len(cases), "cases": policy.redact_obj([{k: v for k, v in c.items() if k != "raw"} for c in cases])}


@mcp.tool()
def list_favorite_cases(account: str = "", refresh_live: bool = False) -> dict[str, Any]:
    """List My Cases & Favorite Cases from the local vault (or refresh live from TrueFiling)."""
    store, vault, policy_store, _, _ = _stores()
    policy = policy_store.load()
    if refresh_live:
        alias = account or store.get_default_alias()
        prof = store.get_account(alias)
        with TrueFilingClient(store=store, alias=prof.alias) as client:
            favs = client.get_favorite_cases()
            vault.upsert_favorite_cases(favs, account_alias=prof.alias, portal_code=prof.portal_code)
    rows = vault.list_favorite_cases(account_alias=account)
    return {"count": len(rows), "cases": policy.redact_obj(rows)}


@mcp.tool()
def get_register_of_actions(
    efsp_case_id: str = "",
    efm_case_id: str = "",
    case_tracking_id: str = "",
    case_number: str = "",
    court_id: str = "",
    account: str = "",
    refresh_live: bool = True,
) -> dict[str, Any]:
    """Fetch and archive a case's live Register of Actions (court docket entries) via `/api/registerofactions/...`."""
    store, vault, policy_store, _, _ = _stores()
    policy = policy_store.load()
    policy.assert_allowed(account=account, case_number=case_number)
    if refresh_live and efsp_case_id and efm_case_id:
        alias = account or store.get_default_alias()
        prof = store.get_account(alias)
        with TrueFilingClient(store=store, alias=prof.alias) as client:
            entries = client.get_register_of_actions(efsp_case_id, efm_case_id, case_tracking_id)
            vault.upsert_register_of_actions(
                entries,
                account_alias=prof.alias,
                portal_code=prof.portal_code,
                court_id=court_id,
                case_number=case_number,
                efsp_case_id=efsp_case_id,
                efm_case_id=efm_case_id,
            )
    rows = vault.list_register_of_actions(case_number=case_number)
    return {"case_number": case_number, "count": len(rows), "entries": policy.redact_obj(rows)}


@mcp.tool()
def list_drafts(account: str = "", refresh_live: bool = False) -> dict[str, Any]:
    """List unsubmitted / incomplete TrueFiling draft bundles."""
    store, vault, policy_store, _, _ = _stores()
    policy = policy_store.load()
    if refresh_live:
        alias = account or store.get_default_alias()
        prof = store.get_account(alias)
        with TrueFilingClient(store=store, alias=prof.alias) as client:
            vault.upsert_drafts(client.get_unsubmitted_drafts(), account_alias=prof.alias, portal_code=prof.portal_code)
    rows = vault.list_drafts(account_alias=account)
    return {"count": len(rows), "drafts": policy.redact_obj(rows)}


@mcp.tool()
def list_filing_recipients(case_id: str, court_id: str, account: str = "") -> dict[str, Any]:
    """List live eService contacts & mandatory court recipients for a case (`GET /filing/getFilingRecipients`)."""
    store, _, policy_store, _, _ = _stores()
    policy = policy_store.load()
    alias = account or store.get_default_alias()
    with TrueFilingClient(store=store, alias=alias) as client:
        recips = client.get_filing_recipients(case_id, court_id)
    return {"count": len(recips), "recipients": policy.redact_obj(recips)}


@mcp.tool()
def list_connections(account: str = "", refresh_live: bool = False) -> dict[str, Any]:
    """List TrueFiling delegated Connections (attorneys, paralegals, CC & service copy permissions)."""
    store, vault, _, _, _ = _stores()
    if refresh_live:
        alias = account or store.get_default_alias()
        prof = store.get_account(alias)
        with TrueFilingClient(store=store, alias=prof.alias) as client:
            vault.upsert_connections(client.get_connections(), account_alias=prof.alias, portal_code=prof.portal_code)
    rows = vault.list_connections(account_alias=account)
    return {"count": len(rows), "connections": rows}


@mcp.tool()
def list_payment_accounts(account: str = "", refresh_live: bool = False) -> dict[str, Any]:
    """List masked TrueFiling payment & fee-waiver accounts (last4 only — never raw card/bank numbers)."""
    store, vault, _, _, _ = _stores()
    if refresh_live:
        alias = account or store.get_default_alias()
        prof = store.get_account(alias)
        with TrueFilingClient(store=store, alias=prof.alias) as client:
            vault.upsert_payment_accounts(client.get_payment_accounts(), account_alias=prof.alias, portal_code=prof.portal_code)
    rows = vault.list_payment_accounts(account_alias=account)
    return {"count": len(rows), "payment_accounts": rows}


@mcp.tool()
def get_billing_summary(case_number: str = "", account: str = "", include_live_transactions: bool = False) -> dict[str, Any]:
    """Summarize filing fees & fee waivers across the local vault (and optionally fetch live TrueFiling transactions)."""
    store, vault, _, _, _ = _stores()
    summary = vault.billing_summary(case_number=case_number)
    if include_live_transactions:
        alias = account or store.get_default_alias()
        with TrueFilingClient(store=store, alias=alias) as client:
            summary["live_transactions"] = client.get_payment_transactions()
    return summary


# --- 4. Draft-First Filing Bundles, eService & Fee Estimation ---


@mcp.tool()
def estimate_filing_fees(submission_payload: dict[str, Any], account: str = "") -> dict[str, Any]:
    """Estimate live TrueFiling court & service fees (`POST /filing/fees`) with zero charges."""
    store, _, _, _, _ = _stores()
    alias = account or store.get_default_alias()
    with TrueFilingClient(store=store, alias=alias) as client:
        return client.estimate_fees(submission_payload)


@mcp.tool()
def create_filing_bundle(
    court_id: str,
    documents: list[dict[str, Any]],
    case_number: str = "",
    efm_case_id: str = "",
    filing_type: str = "eFile and eServe",
    service_recipients: list[dict[str, Any]] | None = None,
    payment_account_id: str = "",
    fee_waiver: bool = False,
    filer_comments: str = "",
    filed_for_user_id: str = "",
    account: str = "",
    mode: str = "dry_run",
    dry_run: bool = True,
    confirm_submit: bool = False,
    estimated_fee_usd: float | None = None,
) -> dict[str, Any]:
    """Prepare a TrueFiling court bundle safely (defaults strictly to `mode='dry_run'`; use `mode='save_draft', dry_run=False` to save a draft with zero fees)."""
    _, _, _, _, wizard = _stores()
    return wizard.prepare_bundle(
        account=account,
        court_id=court_id,
        case_number=case_number,
        efm_case_id=efm_case_id,
        filing_type=filing_type,
        documents=documents,
        service_recipients=service_recipients,
        payment_account_id=payment_account_id,
        fee_waiver=fee_waiver,
        filer_comments=filer_comments,
        filed_for_user_id=filed_for_user_id,
        mode=mode,
        dry_run=dry_run,
        confirm_submit=confirm_submit,
        estimated_fee_usd=estimated_fee_usd,
    )


@mcp.tool()
def create_eservice_bundle(
    court_id: str,
    case_number: str,
    documents: list[dict[str, Any]],
    service_recipients: list[dict[str, Any]],
    account: str = "",
    fee_waiver: bool = False,
    mode: str = "dry_run",
    dry_run: bool = True,
    confirm_submit: bool = False,
) -> dict[str, Any]:
    """Prepare a service-only TrueFiling eService bundle (defaults strictly to `mode='dry_run'`)."""
    return create_filing_bundle(
        court_id=court_id,
        case_number=case_number,
        filing_type="eServe Only",
        documents=documents,
        service_recipients=service_recipients,
        fee_waiver=fee_waiver,
        account=account,
        mode=mode,
        dry_run=dry_run,
        confirm_submit=confirm_submit,
    )


# --- 5. Local PDF-to-Markdown OCR & Calibrated Decisions Search ---


@mcp.tool()
def download_and_convert_docket(
    case_number: str = "",
    limit: int = 100,
    overwrite: bool = False,
    resource_profile: str = "balanced",
) -> dict[str, Any]:
    """Batch-convert vaulted TrueFiling PDFs into auditable Markdown + FTS5 page indexes using CPU/RAM guardrails (`gentle` | `balanced` | `max`)."""
    _, vault, _, _, _ = _stores()
    return download_and_convert_vault_documents(
        vault,
        case_number=case_number,
        limit=limit,
        overwrite=overwrite,
        resource_profile=resource_profile,
    )


@mcp.tool()
def convert_court_pdf(
    pdf_path: str,
    output_dir: str = "",
    overwrite: bool = False,
    resource_profile: str = "balanced",
) -> dict[str, Any]:
    """Convert any local court PDF into auditable Markdown + manifest.json + page PNGs."""
    p = Path(pdf_path).expanduser().resolve()
    out = Path(output_dir).expanduser().resolve() if output_dir.strip() else (p.parent / "markdown")
    return convert_pdf_to_markdown(p, out, overwrite=overwrite, resource_profile=resource_profile)


@mcp.tool()
def verify_markdown_vault(case_number: str = "", limit: int = 500) -> dict[str, Any]:
    """Verify SHA-256 integrity between vaulted TrueFiling PDFs and their generated Markdown manifests."""
    _, vault, _, _, _ = _stores()
    return verify_vault_markdown(vault, case_number=case_number, limit=limit)


@mcp.tool()
def decisions_search_documents(
    query: str,
    case_number: str = "",
    limit: int = 12,
    use_local_model: bool = True,
    model_name: str = "",
) -> dict[str, Any]:
    """Run 100% local calibrated Decisions-style search (via Roshi Model Manager / local LLM or BM25 fallback) over converted TrueFiling pages."""
    _, vault, _, _, _ = _stores()
    return _decisions_search_impl(
        vault,
        query,
        case_number=case_number,
        limit=limit,
        use_local_model=use_local_model,
        model_name=model_name,
    )


# --- 6. Watch Rules, Lockable Policy, Heartbeat, Hosting & Studio PWA ---


@mcp.tool()
def manage_watch_rules(
    action: str = "list",
    rule_id: str = "",
    name: str = "",
    account: str = "",
    case_number: str = "",
    statuses: list[str] | None = None,
    notify_agent_board: bool = True,
    notify_speech: bool = True,
    channel_name: str = "announcements",
    enabled: bool = True,
    cadence: bool | dict[str, Any] = False,
    auto_star: bool = False,
    conversation_id: str = "",
    days_back: int = 180,
    force_all: bool = False,
    fetch_details_for_changed: bool = False,
) -> dict[str, Any]:
    """Manage TrueFiling clerk-status watch rules (`list`, `add`, `remove`, `delete`, `toggle`, `delta_probe`)."""
    store, vault, policy_store, rule_store, _ = _stores()
    act = (action or "list").strip().lower()
    if act == "add":
        rule = rule_store.add_rule(
            name=name or f"Watch {case_number or 'All Cases'}",
            case_number=case_number,
            statuses=statuses,
            notify_agent_board=notify_agent_board,
            notify_speech=notify_speech,
            channel_name=channel_name,
            cadence=cadence,
            auto_star=auto_star,
            conversation_id=conversation_id or None,
            account=account,
        )
        return {"added": True, "rule": rule.to_dict()}
    if act in ("remove", "delete"):
        return rule_store.remove_rule_with_meta(rule_id)
    if act == "toggle":
        r = rule_store.toggle_rule(rule_id, enabled)
        out: dict[str, Any] = {"updated": bool(r), "rule": r.to_dict() if r else None}
        if not enabled and rule_store.last_auto_unstar is not None:
            out["auto_unstar"] = rule_store.last_auto_unstar
        return out
    if act == "delta_probe":
        return delta_probe_filings(
            store=store,
            vault=vault,
            policy_store=policy_store,
            rule_store=rule_store,
            account=account,
            case_number=case_number,
            days_back=days_back,
            force_all=force_all,
            fetch_details_for_changed=fetch_details_for_changed,
        )
    rules = rule_store.list_rules()
    return {"count": len(rules), "rules": [r.to_dict() for r in rules]}


@mcp.tool()
def manage_policy(
    action: str = "status",
    draft_only_mode: bool | None = None,
    max_bundle_fee_usd: float | None = None,
    ignore_case_number: str = "",
    ignore_filing_id: str = "",
) -> dict[str, Any]:
    """Inspect or tighten TrueFiling safety & sealed-case privacy policy (CLI-locked policies cannot be weakened by agents)."""
    _, _, policy_store, _, _ = _stores()
    pol = policy_store.load()
    act = (action or "status").strip().lower()
    if act == "status":
        return pol.to_dict()
    if act == "update":
        if draft_only_mode is not None:
            pol.draft_only_mode = bool(draft_only_mode)
        if max_bundle_fee_usd is not None:
            pol.max_bundle_fee_usd = float(max_bundle_fee_usd)
        if ignore_case_number and ignore_case_number not in pol.ignored_case_numbers:
            pol.ignored_case_numbers.append(ignore_case_number)
        if ignore_filing_id and ignore_filing_id not in pol.ignored_filing_ids:
            pol.ignored_filing_ids.append(ignore_filing_id)
        return policy_store.save(pol, from_cli=False).to_dict()
    raise ValueError("Use action='status' or action='update'. Lock/unlock via `roshi-truefiling-cli policy lock|unlock`.")


@mcp.tool()
def manage_heartbeat(
    action: str = "status",
    interval_minutes: int | None = None,
    idle_pause_minutes: int | None = None,
) -> dict[str, Any]:
    """Control the activity-gated TrueFiling session keep-alive heartbeat (`status`, `start`, `stop`, `ping_now`, `configure`)."""
    hb = get_heartbeat_singleton()
    act = (action or "status").strip().lower()
    if act == "start":
        return hb.start()
    if act == "stop":
        return hb.stop()
    if act == "ping_now":
        return hb.ping_now()
    if act == "configure":
        cfg = load_heartbeat_config()
        if interval_minutes is not None:
            cfg["interval_minutes"] = max(2, int(interval_minutes))
        if idle_pause_minutes is not None:
            cfg["idle_pause_minutes"] = max(5, int(idle_pause_minutes))
        return save_heartbeat_config(cfg)
    return hb.status()


@mcp.tool()
def manage_hosting(action: str = "status", require_auth: bool = True) -> dict[str, Any]:
    """Control Local-Only vs. Opt-In Intranet (LAN) hosting for `https://roshi.truefiling.local/` (`status`, `enable_intranet`, `disable_intranet`, `start`, `stop`, `rotate_token`)."""
    dash = get_dashboard_singleton()
    act = (action or "status").strip().lower()
    if act == "start":
        return dash.start()
    if act == "stop":
        return dash.stop()
    res = handle_hosting_action(act, state_dir=hosting_state_dir(), require_auth=require_auth)
    if act in ("enable_intranet", "disable_intranet", "rotate_token") and dash.is_running:
        dash.restart()
    return res


@mcp.tool()
def manage_dashboard(action: str = "status", port: int = DEFAULT_DASHBOARD_PORT) -> dict[str, Any]:
    """Start, stop, or inspect the localhost TrueFiling Court-Clerk Sanctuary Studio (`https://roshi.truefiling.local/`)."""
    dash = get_dashboard_singleton(port=port)
    act = (action or "status").strip().lower()
    if act == "start":
        return dash.start()
    if act == "stop":
        return dash.stop()
    if act == "restart":
        return dash.restart()
    return dash.status()


@mcp.tool()
def open_dashboard(prefer_installed_app: bool = True) -> dict[str, Any]:
    """Start the local dashboard if needed and open `https://roshi.truefiling.local/` in the installed PWA or chromeless desktop app window."""
    dash = get_dashboard_singleton()
    if not dash.is_running:
        dash.start()
    return open_dashboard_window(prefer_installed_app=prefer_installed_app)


def main() -> None:
    apply_current_process_identity(SERVICE_ID, SERVICE_NAME)
    self_heal_registration_async(DEFAULT_DASHBOARD_PORT)
    mcp.run()


if __name__ == "__main__":
    main()
