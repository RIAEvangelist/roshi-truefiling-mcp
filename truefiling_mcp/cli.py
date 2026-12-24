"""Standalone cross-platform CLI (`roshi-truefiling-cli`) for Hermes, OpenClaw, scripts & terminal power-users."""

from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any

from . import CANONICAL_URL, DEFAULT_DASHBOARD_PORT, SERVICE_ID, SERVICE_NAME, __version__
from .auth import AccountStore
from .client import TrueFilingClient
from .config import DEFAULT_HOST, DEFAULT_PORTAL_CODE, TRUEFILING_PORTALS
from .converter import convert_pdf_to_markdown, download_and_convert_vault_documents, verify_vault_markdown
from .dashboard import get_dashboard_singleton
from .decisions import decisions_search_documents
from .desktop_app import install_local_desktop_app, open_dashboard_window
from .hosting import default_state_dir as hosting_state_dir, handle_hosting_action
from .policy import PolicyStore
from .process_identity import apply_current_process_identity
from .roshi_ecosystem import ensure_canonical_hostname_ready
from .setup_window import ensure_account_setup_if_needed, open_setup_window
from .vault import DocketVault
from .watcher import WatchRuleStore, delta_probe_filings, sync_and_evaluate_watches


def _out(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="roshi-truefiling-cli", description=f"{SERVICE_NAME} v{__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor", help="Run full diagnostics")
    sub.add_parser("portals", help="List built-in TrueFiling 3.0 portal presets")
    sub.add_parser("accounts", help="List configured accounts (safe metadata only)")

    c_conn = sub.add_parser("connect", help="Connect or refresh a TrueFiling account")
    c_conn.add_argument("--account", default="default")
    c_conn.add_argument("--portal", default=DEFAULT_PORTAL_CODE)
    c_conn.add_argument("--portal-url", default="")
    c_conn.add_argument("--mode", default="live", choices=["live", "dedicated", "cookies"])
    c_conn.add_argument("--browser", default="")
    c_conn.add_argument("--cookie-header", default="")

    c_sync = sub.add_parser("sync", help="Sync TrueFiling filings, returned bundles & conformed copies")
    c_sync.add_argument("--account", default="")
    c_sync.add_argument("--days-back", type=int, default=180)
    c_sync.add_argument("--download-docs", action="store_true", default=True)
    c_sync.add_argument("--no-download-docs", dest="download_docs", action="store_false")
    c_sync.add_argument("--download-originals", action="store_true", default=False)

    c_watch = sub.add_parser("watch", help="Watch rules & cheap read-only delta probe (Emissary-compatible JSON)")
    wt_sub = c_watch.add_subparsers(dest="watch_action", required=True)
    wt_sub.add_parser("list", help="List configured watch rules")
    wt_prb = wt_sub.add_parser("probe", help="Run cheap SHA-256 delta probe over TrueFiling filing summaries")
    wt_prb.add_argument("--account", default="")
    wt_prb.add_argument("--case", dest="case_number", default="")
    wt_prb.add_argument("--days-back", type=int, default=180)
    wt_prb.add_argument("--force-all", action="store_true")
    wt_prb.add_argument("--fetch-details", action="store_true")
    wt_prb.add_argument("--snapshot-path", default="")
    wt_tog = wt_sub.add_parser("toggle", help="Enable or disable a watch rule")
    wt_tog.add_argument("rule_id")
    wt_tog_grp = wt_tog.add_mutually_exclusive_group(required=True)
    wt_tog_grp.add_argument("--enable", action="store_true")
    wt_tog_grp.add_argument("--disable", action="store_true")
    wt_del = wt_sub.add_parser("delete", help="Delete a watch rule")
    wt_del.add_argument("rule_id")

    c_fil = sub.add_parser("filings", help="List vaulted filings")
    c_fil.add_argument("--case", default="")
    c_fil.add_argument("--status", default="")
    c_fil.add_argument("--urgent", action="store_true")
    c_fil.add_argument("--limit", type=int, default=50)

    c_ret = sub.add_parser("returned", help="List returned bundles awaiting correction")
    c_ret.add_argument("--account", default="")

    c_srch = sub.add_parser("search", help="Full-text search vaulted filings")
    c_srch.add_argument("query")
    c_srch.add_argument("--limit", type=int, default=25)

    c_dec = sub.add_parser("decisions-search", help="Calibrated local Decisions search over converted court PDFs")
    c_dec.add_argument("query")
    c_dec.add_argument("--case", default="")
    c_dec.add_argument("--limit", type=int, default=12)
    c_dec.add_argument("--no-model", action="store_true")

    c_exp = sub.add_parser("export", help="Export docket to markdown/csv/json")
    c_exp.add_argument("--format", default="markdown", choices=["markdown", "csv", "json"])
    c_exp.add_argument("--case", default="")

    c_conv = sub.add_parser("convert", help="Convert vaulted or single court PDF to Markdown")
    c_conv.add_argument("--pdf", default="")
    c_conv.add_argument("--case", default="")
    c_conv.add_argument("--profile", default="balanced", choices=["gentle", "balanced", "max"])
    c_conv.add_argument("--overwrite", action="store_true")

    sub.add_parser("verify-vault", help="Verify SHA-256 integrity of converted Markdown files")

    c_pol = sub.add_parser("policy", help="Manage CLI-lockable safety & privacy policy")
    c_pol.add_argument("policy_action", choices=["status", "lock", "unlock", "draft-only-on", "draft-only-off", "set-cap"])
    c_pol.add_argument("--max-fee", type=float, default=500.0)

    c_host = sub.add_parser("hosting", help="Manage Local-Only vs Intranet (LAN) hosting")
    c_host.add_argument(
        "hosting_action",
        choices=["status", "enable-intranet", "disable-intranet", "start", "stop", "rotate-token", "open-dashboard", "install-app"],
    )
    c_host.add_argument("--no-auth", action="store_true")

    c_dash = sub.add_parser("dashboard", help="Run localhost studio dashboard in foreground")
    c_dash.add_argument("--host", default=DEFAULT_HOST)
    c_dash.add_argument("--port", type=int, default=DEFAULT_DASHBOARD_PORT)

    sub.add_parser("open-dashboard", help=f"Open {CANONICAL_URL}/ desktop app")
    sub.add_parser("install-app", help="Install local desktop app / PWA shortcut")

    c_heal = sub.add_parser("heal-host", help="Register & sync canonical hostname with Roshi Server Manager")
    c_heal.add_argument("--elevate", action="store_true")

    sub.add_parser("ensure-setup", help="Launch Account Access Setup if no accounts are configured")
    return p


def main(argv: list[str] | None = None) -> int:
    apply_current_process_identity(SERVICE_ID, SERVICE_NAME)
    args = build_parser().parse_args(argv)
    store = AccountStore()
    vault = DocketVault()
    policy_store = PolicyStore(store.config_dir)
    rule_store = WatchRuleStore(store.config_dir)

    if args.cmd == "doctor":
        from .server import truefiling_doctor

        _out(truefiling_doctor())
        return 0
    if args.cmd == "portals":
        _out([p.to_dict() for p in TRUEFILING_PORTALS.values()])
        return 0
    if args.cmd == "accounts":
        _out({"default": store.get_default_alias(), "accounts": [a.safe_dict() for a in store.list_accounts()]})
        return 0
    if args.cmd == "connect":
        if args.mode == "cookies":
            prof = store.import_cookie_header(args.account, args.cookie_header, portal=args.portal, portal_url=args.portal_url)
            with TrueFilingClient(store=store, alias=prof.alias, auto_refresh=False) as client:
                _out(client.verify_session())
            return 0
        _out(
            store.login_via_browser(
                args.account,
                portal=args.portal,
                portal_url=args.portal_url,
                browser_id=args.browser,
                mode=args.mode,
            )
        )
        return 0
    if args.cmd == "sync":
        _out(
            sync_and_evaluate_watches(
                store=store,
                vault=vault,
                policy_store=policy_store,
                rule_store=rule_store,
                account=args.account,
                days_back=args.days_back,
                download_stamped_docs=args.download_docs,
                download_originals=args.download_originals,
            )
        )
        return 0
    if args.cmd == "watch":
        if args.watch_action == "list":
            _out({"rules": [r.to_dict() for r in rule_store.list_rules()]})
            return 0
        if args.watch_action == "probe":
            _out(
                delta_probe_filings(
                    store=store,
                    vault=vault,
                    policy_store=policy_store,
                    rule_store=rule_store,
                    account=args.account,
                    case_number=args.case_number,
                    days_back=args.days_back,
                    force_all=bool(args.force_all),
                    fetch_details_for_changed=bool(args.fetch_details),
                    snapshot_path=args.snapshot_path or None,
                )
            )
            return 0
        if args.watch_action == "toggle":
            rule = rule_store.toggle_rule(args.rule_id, bool(args.enable))
            _out({"updated": bool(rule), "rule": rule.to_dict() if rule else None})
            return 0
        if args.watch_action == "delete":
            _out(rule_store.remove_rule_with_meta(args.rule_id))
            return 0
    if args.cmd == "filings":
        _out(vault.list_filings(case_number=args.case, status=args.status, urgent_only=args.urgent, limit=args.limit))
        return 0
    if args.cmd == "returned":
        _out(vault.list_returned_bundles(account_alias=args.account))
        return 0
    if args.cmd == "search":
        _out(vault.search_docket(args.query, limit=args.limit))
        return 0
    if args.cmd == "decisions-search":
        _out(decisions_search_documents(vault, args.query, case_number=args.case, limit=args.limit, use_local_model=not args.no_model))
        return 0
    if args.cmd == "export":
        _out(vault.export_docket(fmt=args.format, case_number=args.case))
        return 0
    if args.cmd == "convert":
        if args.pdf:
            _out(convert_pdf_to_markdown(args.pdf, "markdown", overwrite=args.overwrite, resource_profile=args.profile))
        else:
            _out(download_and_convert_vault_documents(vault, case_number=args.case, overwrite=args.overwrite, resource_profile=args.profile))
        return 0
    if args.cmd == "verify-vault":
        _out(verify_vault_markdown(vault))
        return 0
    if args.cmd == "policy":
        pol = policy_store.load()
        act = args.policy_action
        if act == "status":
            _out(pol.to_dict())
            return 0
        if act == "lock":
            pol.locked = True
        elif act == "unlock":
            pol.locked = False
        elif act == "draft-only-on":
            pol.draft_only_mode = True
        elif act == "draft-only-off":
            pol.draft_only_mode = False
        elif act == "set-cap":
            pol.max_bundle_fee_usd = float(args.max_fee)
        _out(policy_store.save(pol, from_cli=True).to_dict())
        return 0
    if args.cmd == "hosting":
        act = args.hosting_action.replace("-", "_")
        if act == "open_dashboard":
            dash = get_dashboard_singleton()
            if not dash.is_running:
                dash.start()
            _out(open_dashboard_window())
            return 0
        if act == "install_app":
            _out(install_local_desktop_app())
            return 0
        if act == "start":
            _out(get_dashboard_singleton().start())
            return 0
        if act == "stop":
            _out(get_dashboard_singleton().stop())
            return 0
        _out(handle_hosting_action(act, state_dir=hosting_state_dir(), require_auth=not args.no_auth))
        return 0
    if args.cmd == "dashboard":
        dash = get_dashboard_singleton(host=args.host, port=args.port)
        _out(dash.start())
        try:
            while dash.is_running:
                time.sleep(1.0)
        except KeyboardInterrupt:
            dash.stop()
        return 0
    if args.cmd == "open-dashboard":
        dash = get_dashboard_singleton()
        if not dash.is_running:
            dash.start()
        _out(open_dashboard_window())
        return 0
    if args.cmd == "install-app":
        _out(install_local_desktop_app())
        return 0
    if args.cmd == "heal-host":
        _out(ensure_canonical_hostname_ready(port=DEFAULT_DASHBOARD_PORT, auto_elevate=bool(args.elevate)))
        return 0
    if args.cmd == "ensure-setup":
        _out(ensure_account_setup_if_needed(store))
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
