"""Comprehensive unit & integration tests for Roshi's TrueFiling MCP (100% synthetic fixtures)."""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path

import pytest

from truefiling_mcp import CANONICAL_HOSTNAME, DEFAULT_DASHBOARD_PORT, SERVICE_ID
from truefiling_mcp.auth import AccountStore, parse_cookie_header_string
from truefiling_mcp.config import resolve_portal
from truefiling_mcp.dashboard import TrueFilingDashboardServer
from truefiling_mcp.decisions import decisions_search_documents
from truefiling_mcp.parsers import (
    parse_cases,
    parse_connections,
    parse_courts,
    parse_current_user,
    parse_filing_details,
    parse_filing_history,
    parse_payment_accounts,
    parse_register_of_actions,
    parse_returned_bundles,
    parse_unsubmitted_drafts,
)
from truefiling_mcp.policy import PolicyLockedError, PolicyStore, PolicyViolationError
from truefiling_mcp.vault import DocketVault
from truefiling_mcp.wizard import TrueFilingBundleWizard, validate_local_documents


def test_portal_resolution():
    tf = resolve_portal("truefiling")
    assert tf.origin == "https://tf3.truefiling.com"
    ca = resolve_portal("ca")
    assert ca.origin == "https://tf3.truefiling.com"
    mi = resolve_portal("mifile")
    assert mi.origin == "https://mifile.courts.michigan.gov"
    custom = resolve_portal(custom_url="https://courts.example.gov/login")
    assert custom.origin == "https://courts.example.gov"
    with pytest.raises(ValueError):
        resolve_portal("unknown_state_xyz")


def test_encrypted_account_store_never_leaks_secrets(tmp_path: Path):
    store = AccountStore(config_dir=tmp_path / "state")
    prof = store.save_credentials("appeals_test", "jane.doe@example.com", "Sup3rS3cret!Pass", portal="california")
    assert prof.has_stored_credentials is True
    safe = prof.safe_dict()
    assert "password" not in json.dumps(safe).lower()
    assert "Sup3rS3cret!Pass" not in json.dumps(safe)
    creds = store.load_credentials("appeals_test")
    assert creds == {"email": "jane.doe@example.com", "password": "Sup3rS3cret!Pass"}

    cookies = parse_cookie_header_string(".AspNetCore.Cookies=tok_example_123; __RequestVerificationToken=csrf_456")
    assert len(cookies) == 2
    store.save_session_bundle("appeals_test", cookies=cookies)
    loaded = store.load_session_bundle("appeals_test")
    assert len(loaded["cookies"]) == 2
    assert store.remove_account("appeals_test") is True


def test_truefiling_parsers_handle_real_shapes():
    user = parse_current_user({"id": "u-100", "firstName": "Jane", "lastName": "Doe", "email": "jane@example.com", "barNumber": "999001"})
    assert user["full_name"] == "Jane Doe"
    assert user["bar_number"] == "999001"

    courts = parse_courts([{"courtId": "ca-6dca", "courtName": "CA 6th District Court of Appeal", "state": "CA"}])
    assert courts[0]["court_id"] == "ca-6dca"

    filings = parse_filing_history([
        {
            "filingId": "TF-9001",
            "bundleIndex": "B-101",
            "courtId": "ca-6dca",
            "courtName": "CA 6th District Court of Appeal",
            "caseNumber": "A170001",
            "caseTitle": "Doe v. Smith",
            "documentTitle": "Appellant's Opening Brief",
            "status": "Returned for Correction",
            "clerkComments": "Please add PDF bookmarks per Rule 8.74.",
            "totalFee": 0.0,
            "feeWaiver": True,
        }
    ])
    assert len(filings) == 1
    assert filings[0]["is_returned"] is True
    assert "bookmarks" in filings[0]["clerk_comments"]

    det = parse_filing_details({
        "filingId": "TF-9001",
        "documents": [{"documentId": "D1", "fileName": "opening_brief.pdf"}],
        "serviceRecipients": [{"name": "John Smith", "email": "john.smith@example.com", "status": "Served"}],
    })
    assert len(det["documents"]) == 1
    assert det["service_recipients"][0]["recipient_email"] == "john.smith@example.com"

    rbs = parse_returned_bundles([{"returnedBundleId": "RB-44", "caseNumber": "A170001", "clerkComments": "Missing signature"}])
    assert rbs[0]["returned_bundle_id"] == "RB-44"

    drafts = parse_unsubmitted_drafts([{"incompleteFilingId": "DR-7", "caseNumber": "A170001", "description": "Motion to Augment"}])
    assert drafts[0]["draft_id"] == "DR-7"

    cases = parse_cases([{"efspCaseId": "C1", "efmCaseId": "E1", "caseNumber": "A170001", "caseTitle": "Doe v. Smith"}])
    assert cases[0]["case_number"] == "A170001"

    roa = parse_register_of_actions([{"id": "1", "actionDate": "2026-05-01", "description": "Notice of Appeal Filed", "authorOfAction": "Jane Doe"}])
    assert roa[0]["author"] == "Jane Doe"

    conns = parse_connections([{"connectionId": "CN-1", "fullName": "Alex Paralegal", "email": "alex@example.com", "canFileOnBehalf": True}])
    assert conns[0]["can_file_on_behalf"] is True

    accts = parse_payment_accounts([{"accountId": "PA-1", "name": "Visa Card", "maskedNumber": "4111-XXXX-XXXX-4242"}])
    assert accts[0]["last4"] == "4242"


def test_vault_fts5_roa_decisions_and_exports(tmp_path: Path):
    vault = DocketVault(vault_dir=tmp_path / "vault", exports_dir=tmp_path / "exports")
    r1 = vault.upsert_filing(
        {
            "filing_id": "TF-500",
            "case_number": "A170001",
            "case_title": "Doe v. Smith",
            "court_name": "Court of Appeal",
            "document_title": "Petition for Writ of Mandate",
            "status": "Submitted",
            "fees_total": 775.0,
        }
    )
    assert r1["changed"] is True
    r2 = vault.upsert_filing(
        {
            "filing_id": "TF-500",
            "case_number": "A170001",
            "status": "Accepted",
            "clerk_comments": "Filed and stamped.",
        }
    )
    assert r2["changed"] is True
    assert r2["previous_status"] == "Submitted"

    full = vault.get_filing("TF-500")
    assert full is not None
    assert len(full["status_history"]) == 2

    hits = vault.search_docket("Mandate")
    assert len(hits) == 1 and hits[0]["filing_id"] == "TF-500"

    vault.upsert_register_of_actions(
        [{"entry_id": "10", "action_date": "2026-05-02", "description": "Record filed"}],
        case_number="A170001",
    )
    assert len(vault.list_register_of_actions(case_number="A170001")) == 1

    vault.upsert_document_pages(
        filing_id="TF-500",
        doc_id="D1",
        category="file_stamped",
        case_number="A170001",
        pages=[{"page_number": 1, "text": "Emergency request for immediate stay pending appeal and fee waiver order."}],
    )
    dec = decisions_search_documents(vault, "fee waiver stay", case_number="A170001", use_local_model=False)
    assert dec["total_matches"] == 1
    assert dec["backend"] == "bm25_fallback"

    bill = vault.billing_summary(case_number="A170001")
    assert bill["total_fees_usd"] == 775.0

    for fmt in ("markdown", "csv", "json"):
        exp = vault.export_docket(fmt=fmt, case_number="A170001")
        assert Path(exp["path"]).is_file()


def test_policy_lock_and_wizard_safety(tmp_path: Path):
    pstore = PolicyStore(tmp_path / "state")
    pol = pstore.load()
    pol.draft_only_mode = True
    pol.max_bundle_fee_usd = 100.0
    pol.ignored_case_numbers.append("SEALED-999")
    pol.locked = True
    pstore.save(pol, from_cli=True)

    with pytest.raises(PolicyLockedError):
        pol.draft_only_mode = False
        pstore.save(pol, from_cli=False)

    with pytest.raises(PolicyViolationError):
        pstore.load().assert_allowed(case_number="SEALED-999")

    sample_pdf = tmp_path / "brief.pdf"
    sample_pdf.write_bytes(b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n")
    v = validate_local_documents([{"path": str(sample_pdf), "document_type": "Opening Brief"}])
    assert v["valid"] is True
    assert len(v["documents"][0]["sha256"]) == 64

    astore = AccountStore(config_dir=tmp_path / "state")
    astore.get_or_create_account("testacct", portal="california")
    wiz = TrueFilingBundleWizard(store=astore, policy_store=pstore, vault_dir=tmp_path / "vault")

    dry = wiz.prepare_bundle(
        account="testacct",
        court_id="ca-6dca",
        case_number="A170001",
        documents=[{"path": str(sample_pdf), "document_type": "Opening Brief"}],
    )
    assert dry["dry_run"] is True
    assert dry["submitted"] is False

    with pytest.raises(PolicyViolationError):
        wiz.prepare_bundle(
            account="testacct",
            court_id="ca-6dca",
            case_number="A170001",
            documents=[{"path": str(sample_pdf), "document_type": "Opening Brief"}],
            mode="submit",
            dry_run=False,
            confirm_submit=True,
        )


def test_dashboard_live_http_endpoints(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("TRUEFILING_MCP_CONFIG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("TRUEFILING_MCP_VAULT_DIR", str(tmp_path / "vault"))
    srv = TrueFilingDashboardServer(port=0)
    # Use ephemeral free port by binding manually via temporary high port
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free_port = s.getsockname()[1]
    srv = TrueFilingDashboardServer(port=free_port)
    srv.start()
    try:
        base = f"http://127.0.0.1:{free_port}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{base}/api/v1/health", timeout=5) as r:
            health = json.loads(r.read().decode("utf-8"))
            assert health["status"] == "ok"
            assert health["service"] == SERVICE_ID
        with opener.open(f"{base}/", timeout=5) as r:
            html = r.read().decode("utf-8")
            assert "Roshi's TrueFiling MCP" in html
            assert "mokugyo.png" in html
            assert "btnTheater" in html
            assert "btnFullscreen" in html
        with opener.open(f"{base}/setup", timeout=5) as r:
            setup_html = r.read().decode("utf-8")
            assert "browserCards" in setup_html
        with opener.open(f"{base}/manifest.webmanifest", timeout=5) as r:
            man = json.loads(r.read().decode("utf-8"))
            assert man["short_name"] == "Roshi TrueFiling"
        with opener.open(f"{base}/api/v1/auth/browsers", timeout=5) as r:
            bdata = json.loads(r.read().decode("utf-8"))
            assert "ws_url" not in json.dumps(bdata)
    finally:
        srv.stop()

    assert CANONICAL_HOSTNAME == "roshi.truefiling.local"
    assert DEFAULT_DASHBOARD_PORT == 8799
