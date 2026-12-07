"""Non-destructive SQLite FTS5 Legal Docket & SHA-256 Conformed-Copy Vault for TrueFiling 3.0.

Stored strictly outside source repositories under `<TWiN/Roshi-MCP>/truefiling/vault/vault.db`
(and exports under `<TWiN/Roshi-MCP>/truefiling/exports/`).

Stores:
  - `filings`: Synced filings & bundles across all TrueFiling 3.0 portals
  - `returned_bundles`: Returned-for-correction bundles with exact clerk comments & deadlines
  - `filing_status_history`: Append-only chain-of-custody log of every status change & clerk comment
  - `filing_documents`: SHA-256 verified File-Stamped copies, Originals, Proofs of Service, Receipts,
    plus converted Markdown & OCR metadata
  - `eserve_events`: eService recipient delivery / open tracking
  - `drafts`: Unsubmitted / incomplete TrueFiling drafts
  - `register_of_actions`: Live synced Register of Actions (court docket entries)
  - `favorite_cases`: Synced My Cases & Favorite Cases
  - `connections`: Delegated filer / paralegal-attorney connections
  - `payment_accounts`: Strictly masked payment & fee-waiver accounts (last4 only)
  - `document_pages` + `document_pages_fts`: Page-level OCR text for calibrated local Decisions search
  - `docket_fts`: Millisecond FTS5 full-text search across filings, clerk comments, cases & ROA
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from .config import DEFAULT_EXPORTS_DIR, DEFAULT_VAULT_DIR, URGENT_STATUSES


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _safe_slug(val: str, fallback: str = "unassigned") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (val or "").strip()).strip("_.")
    return cleaned[:96] or fallback


class DocketVault:
    """SQLite FTS5 vault + organized file store for multi-portal TrueFiling dockets & conformed copies."""

    def __init__(self, vault_dir: Path | None = None, exports_dir: Path | None = None) -> None:
        self.vault_dir = Path(vault_dir or DEFAULT_VAULT_DIR)
        self.exports_dir = Path(exports_dir or DEFAULT_EXPORTS_DIR)
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.vault_dir / "vault.db"
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS filings (
                    filing_id TEXT PRIMARY KEY,
                    account_alias TEXT NOT NULL DEFAULT 'default',
                    portal_code TEXT DEFAULT 'truefiling',
                    bundle_id TEXT DEFAULT '',
                    bundle_index TEXT DEFAULT '',
                    transaction_id TEXT DEFAULT '',
                    court_id TEXT DEFAULT '',
                    court_name TEXT DEFAULT '',
                    case_number TEXT DEFAULT '',
                    case_title TEXT DEFAULT '',
                    efsp_case_id TEXT DEFAULT '',
                    efm_case_id TEXT DEFAULT '',
                    case_tracking_id TEXT DEFAULT '',
                    document_type TEXT DEFAULT '',
                    document_title TEXT DEFAULT '',
                    status TEXT DEFAULT '',
                    clerk_comments TEXT DEFAULT '',
                    filer_comments TEXT DEFAULT '',
                    filer_name TEXT DEFAULT '',
                    filed_for TEXT DEFAULT '',
                    submitted_at TEXT DEFAULT '',
                    status_at TEXT DEFAULT '',
                    fees_total REAL,
                    fee_waiver INTEGER DEFAULT 0,
                    has_stamped_copy INTEGER DEFAULT 0,
                    has_proof_of_service INTEGER DEFAULT 0,
                    is_returned INTEGER DEFAULT 0,
                    returned_bundle_id TEXT DEFAULT '',
                    first_seen_at TEXT NOT NULL,
                    last_synced_at TEXT NOT NULL,
                    raw_json TEXT DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS returned_bundles (
                    returned_bundle_id TEXT PRIMARY KEY,
                    account_alias TEXT NOT NULL DEFAULT 'default',
                    portal_code TEXT DEFAULT 'truefiling',
                    original_bundle_id TEXT DEFAULT '',
                    court_id TEXT DEFAULT '',
                    court_name TEXT DEFAULT '',
                    case_number TEXT DEFAULT '',
                    case_title TEXT DEFAULT '',
                    status TEXT DEFAULT '',
                    clerk_comments TEXT DEFAULT '',
                    returned_at TEXT DEFAULT '',
                    expiration_date TEXT DEFAULT '',
                    document_count INTEGER DEFAULT 0,
                    last_synced_at TEXT NOT NULL,
                    raw_json TEXT DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS filing_status_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    filing_id TEXT NOT NULL,
                    account_alias TEXT NOT NULL,
                    portal_code TEXT DEFAULT '',
                    previous_status TEXT DEFAULT '',
                    new_status TEXT NOT NULL,
                    clerk_comments TEXT DEFAULT '',
                    observed_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS filing_documents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    filing_id TEXT NOT NULL,
                    doc_id TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'file_stamped',
                    title TEXT DEFAULT '',
                    filename TEXT DEFAULT '',
                    doc_status TEXT DEFAULT '',
                    local_path TEXT DEFAULT '',
                    sha256 TEXT DEFAULT '',
                    size_bytes INTEGER DEFAULT 0,
                    content_type TEXT DEFAULT '',
                    downloaded_at TEXT DEFAULT '',
                    markdown_path TEXT DEFAULT '',
                    manifest_path TEXT DEFAULT '',
                    markdown_sha256 TEXT DEFAULT '',
                    page_count INTEGER DEFAULT 0,
                    stamp_summary TEXT DEFAULT '',
                    checkbox_count INTEGER DEFAULT 0,
                    checked_count INTEGER DEFAULT 0,
                    converter_engine TEXT DEFAULT '',
                    converted_at TEXT DEFAULT '',
                    UNIQUE(filing_id, doc_id, category)
                );

                CREATE TABLE IF NOT EXISTS eserve_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    filing_id TEXT NOT NULL,
                    recipient_name TEXT DEFAULT '',
                    recipient_email TEXT NOT NULL,
                    party_name TEXT DEFAULT '',
                    service_method TEXT DEFAULT '',
                    status TEXT DEFAULT '',
                    sent_at TEXT DEFAULT '',
                    opened_at TEXT DEFAULT '',
                    is_opened INTEGER DEFAULT 0,
                    observed_at TEXT NOT NULL,
                    UNIQUE(filing_id, recipient_email, service_method)
                );

                CREATE TABLE IF NOT EXISTS drafts (
                    draft_id TEXT PRIMARY KEY,
                    account_alias TEXT NOT NULL DEFAULT 'default',
                    portal_code TEXT DEFAULT 'truefiling',
                    court_id TEXT DEFAULT '',
                    court_name TEXT DEFAULT '',
                    case_number TEXT DEFAULT '',
                    case_title TEXT DEFAULT '',
                    description TEXT DEFAULT '',
                    filed_for TEXT DEFAULT '',
                    created_at TEXT DEFAULT '',
                    updated_at TEXT DEFAULT '',
                    last_synced_at TEXT NOT NULL,
                    raw_json TEXT DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS register_of_actions (
                    roa_uid TEXT PRIMARY KEY,
                    account_alias TEXT NOT NULL DEFAULT 'default',
                    portal_code TEXT DEFAULT 'truefiling',
                    court_id TEXT DEFAULT '',
                    case_number TEXT DEFAULT '',
                    efsp_case_id TEXT DEFAULT '',
                    efm_case_id TEXT DEFAULT '',
                    entry_id TEXT DEFAULT '',
                    action_date TEXT DEFAULT '',
                    action_type TEXT DEFAULT '',
                    description TEXT DEFAULT '',
                    author TEXT DEFAULT '',
                    comments TEXT DEFAULT '',
                    document_id TEXT DEFAULT '',
                    last_synced_at TEXT NOT NULL,
                    raw_json TEXT DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS favorite_cases (
                    case_uid TEXT PRIMARY KEY,
                    account_alias TEXT NOT NULL DEFAULT 'default',
                    portal_code TEXT DEFAULT 'truefiling',
                    favorite_id TEXT DEFAULT '',
                    efsp_case_id TEXT DEFAULT '',
                    efm_case_id TEXT DEFAULT '',
                    case_tracking_id TEXT DEFAULT '',
                    case_docket_id TEXT DEFAULT '',
                    court_id TEXT DEFAULT '',
                    court_name TEXT DEFAULT '',
                    case_number TEXT DEFAULT '',
                    case_title TEXT DEFAULT '',
                    case_type TEXT DEFAULT '',
                    case_status TEXT DEFAULT '',
                    filing_date TEXT DEFAULT '',
                    last_synced_at TEXT NOT NULL,
                    raw_json TEXT DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS connections (
                    connection_uid TEXT PRIMARY KEY,
                    account_alias TEXT NOT NULL DEFAULT 'default',
                    portal_code TEXT DEFAULT 'truefiling',
                    connection_id TEXT DEFAULT '',
                    user_id TEXT DEFAULT '',
                    full_name TEXT DEFAULT '',
                    email TEXT DEFAULT '',
                    role TEXT DEFAULT '',
                    status TEXT DEFAULT '',
                    can_file_on_behalf INTEGER DEFAULT 0,
                    receive_cc INTEGER DEFAULT 0,
                    receive_service_copy INTEGER DEFAULT 0,
                    last_synced_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS payment_accounts (
                    account_uid TEXT PRIMARY KEY,
                    account_alias TEXT NOT NULL DEFAULT 'default',
                    portal_code TEXT DEFAULT 'truefiling',
                    account_id TEXT DEFAULT '',
                    name TEXT DEFAULT '',
                    account_type TEXT DEFAULT '',
                    card_type TEXT DEFAULT '',
                    last4 TEXT DEFAULT '',
                    is_default INTEGER DEFAULT 0,
                    is_waiver INTEGER DEFAULT 0,
                    is_active INTEGER DEFAULT 1,
                    expiration TEXT DEFAULT '',
                    last_synced_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS document_pages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    filing_id TEXT NOT NULL,
                    doc_id TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'file_stamped',
                    case_number TEXT DEFAULT '',
                    page_number INTEGER NOT NULL,
                    text_content TEXT DEFAULT '',
                    stamp_text TEXT DEFAULT '',
                    markdown_path TEXT DEFAULT '',
                    image_path TEXT DEFAULT '',
                    updated_at TEXT NOT NULL,
                    UNIQUE(filing_id, doc_id, category, page_number)
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS docket_fts USING fts5(
                    filing_id,
                    case_number,
                    case_title,
                    court_name,
                    document_title,
                    status,
                    clerk_comments,
                    filer_name
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS document_pages_fts USING fts5(
                    filing_id,
                    doc_id,
                    case_number,
                    page_number,
                    text_content,
                    stamp_text
                );
                """
            )

    def filing_docs_dir(self, case_number: str, filing_id: str, category: str = "file_stamped") -> Path:
        case_slug = _safe_slug(case_number, fallback="unassigned_case")
        filing_slug = _safe_slug(filing_id, fallback="filing")
        cat_slug = _safe_slug(category, fallback="file_stamped")
        d = self.vault_dir / "cases" / case_slug / "filings" / filing_slug / cat_slug
        d.mkdir(parents=True, exist_ok=True)
        return d

    def upsert_filing(
        self,
        filing: dict[str, Any],
        *,
        account_alias: str = "default",
        portal_code: str = "truefiling",
    ) -> dict[str, Any]:
        """Upsert a filing and record append-only status transitions."""
        fid = str(filing.get("filing_id") or "").strip()
        if not fid:
            raise ValueError("filing_id is required")
        now = _now_iso()
        new_status = str(filing.get("status") or "")
        clerk_comments = str(filing.get("clerk_comments") or "")
        changed_status = False
        prev_status = ""

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT status, clerk_comments, first_seen_at FROM filings WHERE filing_id = ?",
                (fid,),
            ).fetchone()
            first_seen = existing["first_seen_at"] if existing else now
            if existing:
                prev_status = str(existing["status"] or "")
                prev_comments = str(existing["clerk_comments"] or "")
                if prev_status != new_status or (clerk_comments and clerk_comments != prev_comments):
                    changed_status = True
            else:
                changed_status = True

            conn.execute(
                """
                INSERT INTO filings (
                    filing_id, account_alias, portal_code, bundle_id, bundle_index, transaction_id,
                    court_id, court_name, case_number, case_title, efsp_case_id, efm_case_id,
                    case_tracking_id, document_type, document_title, status, clerk_comments,
                    filer_comments, filer_name, filed_for, submitted_at, status_at, fees_total,
                    fee_waiver, has_stamped_copy, has_proof_of_service, is_returned,
                    returned_bundle_id, first_seen_at, last_synced_at, raw_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(filing_id) DO UPDATE SET
                    account_alias=excluded.account_alias,
                    portal_code=excluded.portal_code,
                    bundle_id=CASE WHEN excluded.bundle_id != '' THEN excluded.bundle_id ELSE filings.bundle_id END,
                    bundle_index=CASE WHEN excluded.bundle_index != '' THEN excluded.bundle_index ELSE filings.bundle_index END,
                    transaction_id=CASE WHEN excluded.transaction_id != '' THEN excluded.transaction_id ELSE filings.transaction_id END,
                    court_id=CASE WHEN excluded.court_id != '' THEN excluded.court_id ELSE filings.court_id END,
                    court_name=CASE WHEN excluded.court_name != '' THEN excluded.court_name ELSE filings.court_name END,
                    case_number=CASE WHEN excluded.case_number != '' THEN excluded.case_number ELSE filings.case_number END,
                    case_title=CASE WHEN excluded.case_title != '' THEN excluded.case_title ELSE filings.case_title END,
                    efsp_case_id=CASE WHEN excluded.efsp_case_id != '' THEN excluded.efsp_case_id ELSE filings.efsp_case_id END,
                    efm_case_id=CASE WHEN excluded.efm_case_id != '' THEN excluded.efm_case_id ELSE filings.efm_case_id END,
                    case_tracking_id=CASE WHEN excluded.case_tracking_id != '' THEN excluded.case_tracking_id ELSE filings.case_tracking_id END,
                    document_type=CASE WHEN excluded.document_type != '' THEN excluded.document_type ELSE filings.document_type END,
                    document_title=CASE WHEN excluded.document_title != '' THEN excluded.document_title ELSE filings.document_title END,
                    status=excluded.status,
                    clerk_comments=CASE WHEN excluded.clerk_comments != '' THEN excluded.clerk_comments ELSE filings.clerk_comments END,
                    filer_comments=CASE WHEN excluded.filer_comments != '' THEN excluded.filer_comments ELSE filings.filer_comments END,
                    filer_name=CASE WHEN excluded.filer_name != '' THEN excluded.filer_name ELSE filings.filer_name END,
                    filed_for=CASE WHEN excluded.filed_for != '' THEN excluded.filed_for ELSE filings.filed_for END,
                    submitted_at=CASE WHEN excluded.submitted_at != '' THEN excluded.submitted_at ELSE filings.submitted_at END,
                    status_at=CASE WHEN excluded.status_at != '' THEN excluded.status_at ELSE filings.status_at END,
                    fees_total=COALESCE(excluded.fees_total, filings.fees_total),
                    fee_waiver=excluded.fee_waiver,
                    has_stamped_copy=MAX(filings.has_stamped_copy, excluded.has_stamped_copy),
                    has_proof_of_service=MAX(filings.has_proof_of_service, excluded.has_proof_of_service),
                    is_returned=excluded.is_returned,
                    returned_bundle_id=CASE WHEN excluded.returned_bundle_id != '' THEN excluded.returned_bundle_id ELSE filings.returned_bundle_id END,
                    last_synced_at=excluded.last_synced_at,
                    raw_json=excluded.raw_json
                """,
                (
                    fid,
                    account_alias,
                    portal_code,
                    str(filing.get("bundle_id") or ""),
                    str(filing.get("bundle_index") or ""),
                    str(filing.get("transaction_id") or ""),
                    str(filing.get("court_id") or ""),
                    str(filing.get("court_name") or ""),
                    str(filing.get("case_number") or ""),
                    str(filing.get("case_title") or ""),
                    str(filing.get("efsp_case_id") or ""),
                    str(filing.get("efm_case_id") or ""),
                    str(filing.get("case_tracking_id") or ""),
                    str(filing.get("document_type") or ""),
                    str(filing.get("document_title") or ""),
                    new_status,
                    clerk_comments,
                    str(filing.get("filer_comments") or ""),
                    str(filing.get("filer_name") or ""),
                    str(filing.get("filed_for") or ""),
                    str(filing.get("submitted_at") or ""),
                    str(filing.get("status_at") or ""),
                    filing.get("fees_total"),
                    1 if filing.get("fee_waiver") else 0,
                    1 if filing.get("has_stamped_copy") else 0,
                    1 if filing.get("has_proof_of_service") else 0,
                    1 if filing.get("is_returned") else 0,
                    str(filing.get("returned_bundle_id") or ""),
                    first_seen,
                    now,
                    json.dumps(filing.get("raw") or filing, default=str),
                ),
            )

            if changed_status:
                conn.execute(
                    """
                    INSERT INTO filing_status_history (
                        filing_id, account_alias, portal_code, previous_status, new_status, clerk_comments, observed_at
                    ) VALUES (?,?,?,?,?,?,?)
                    """,
                    (fid, account_alias, portal_code, prev_status, new_status, clerk_comments, now),
                )

            merged_row = conn.execute(
                """
                SELECT filing_id, case_number, case_title, court_name, document_title, status, clerk_comments, filer_name
                FROM filings WHERE filing_id = ?
                """,
                (fid,),
            ).fetchone()
            conn.execute("DELETE FROM docket_fts WHERE filing_id = ?", (fid,))
            if merged_row:
                conn.execute(
                    """
                    INSERT INTO docket_fts (
                        filing_id, case_number, case_title, court_name, document_title, status, clerk_comments, filer_name
                    ) VALUES (?,?,?,?,?,?,?,?)
                    """,
                    (
                        merged_row["filing_id"],
                        merged_row["case_number"] or "",
                        merged_row["case_title"] or "",
                        merged_row["court_name"] or "",
                        merged_row["document_title"] or "",
                        merged_row["status"] or "",
                        merged_row["clerk_comments"] or "",
                        merged_row["filer_name"] or "",
                    ),
                )

        return {
            "filing_id": fid,
            "changed": changed_status,
            "previous_status": prev_status,
            "new_status": new_status,
            "is_urgent": new_status in URGENT_STATUSES or bool(filing.get("is_returned")),
        }

    def upsert_returned_bundle(
        self,
        bundle: dict[str, Any],
        *,
        account_alias: str = "default",
        portal_code: str = "truefiling",
    ) -> None:
        rid = str(bundle.get("returned_bundle_id") or "").strip()
        if not rid:
            return
        now = _now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO returned_bundles (
                    returned_bundle_id, account_alias, portal_code, original_bundle_id,
                    court_id, court_name, case_number, case_title, status, clerk_comments,
                    returned_at, expiration_date, document_count, last_synced_at, raw_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(returned_bundle_id) DO UPDATE SET
                    status=excluded.status,
                    clerk_comments=CASE WHEN excluded.clerk_comments != '' THEN excluded.clerk_comments ELSE returned_bundles.clerk_comments END,
                    returned_at=CASE WHEN excluded.returned_at != '' THEN excluded.returned_at ELSE returned_bundles.returned_at END,
                    expiration_date=CASE WHEN excluded.expiration_date != '' THEN excluded.expiration_date ELSE returned_bundles.expiration_date END,
                    document_count=excluded.document_count,
                    last_synced_at=excluded.last_synced_at,
                    raw_json=excluded.raw_json
                """,
                (
                    rid,
                    account_alias,
                    portal_code,
                    str(bundle.get("original_bundle_id") or ""),
                    str(bundle.get("court_id") or ""),
                    str(bundle.get("court_name") or ""),
                    str(bundle.get("case_number") or ""),
                    str(bundle.get("case_title") or ""),
                    str(bundle.get("status") or "Returned for Correction"),
                    str(bundle.get("clerk_comments") or ""),
                    str(bundle.get("returned_at") or ""),
                    str(bundle.get("expiration_date") or ""),
                    int(bundle.get("document_count") or 0),
                    now,
                    json.dumps(bundle.get("raw") or bundle, default=str),
                ),
            )

    def upsert_document(self, filing_id: str, doc: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO filing_documents (
                    filing_id, doc_id, category, title, filename, doc_status, local_path,
                    sha256, size_bytes, content_type, downloaded_at, markdown_path,
                    manifest_path, markdown_sha256, page_count, stamp_summary,
                    checkbox_count, checked_count, converter_engine, converted_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(filing_id, doc_id, category) DO UPDATE SET
                    title=CASE WHEN excluded.title != '' THEN excluded.title ELSE filing_documents.title END,
                    filename=CASE WHEN excluded.filename != '' THEN excluded.filename ELSE filing_documents.filename END,
                    doc_status=CASE WHEN excluded.doc_status != '' THEN excluded.doc_status ELSE filing_documents.doc_status END,
                    local_path=CASE WHEN excluded.local_path != '' THEN excluded.local_path ELSE filing_documents.local_path END,
                    sha256=CASE WHEN excluded.sha256 != '' THEN excluded.sha256 ELSE filing_documents.sha256 END,
                    size_bytes=CASE WHEN excluded.size_bytes > 0 THEN excluded.size_bytes ELSE filing_documents.size_bytes END,
                    content_type=CASE WHEN excluded.content_type != '' THEN excluded.content_type ELSE filing_documents.content_type END,
                    downloaded_at=CASE WHEN excluded.downloaded_at != '' THEN excluded.downloaded_at ELSE filing_documents.downloaded_at END,
                    markdown_path=CASE WHEN excluded.markdown_path != '' THEN excluded.markdown_path ELSE filing_documents.markdown_path END,
                    manifest_path=CASE WHEN excluded.manifest_path != '' THEN excluded.manifest_path ELSE filing_documents.manifest_path END,
                    markdown_sha256=CASE WHEN excluded.markdown_sha256 != '' THEN excluded.markdown_sha256 ELSE filing_documents.markdown_sha256 END,
                    page_count=CASE WHEN excluded.page_count > 0 THEN excluded.page_count ELSE filing_documents.page_count END,
                    stamp_summary=CASE WHEN excluded.stamp_summary != '' THEN excluded.stamp_summary ELSE filing_documents.stamp_summary END,
                    checkbox_count=MAX(filing_documents.checkbox_count, excluded.checkbox_count),
                    checked_count=MAX(filing_documents.checked_count, excluded.checked_count),
                    converter_engine=CASE WHEN excluded.converter_engine != '' THEN excluded.converter_engine ELSE filing_documents.converter_engine END,
                    converted_at=CASE WHEN excluded.converted_at != '' THEN excluded.converted_at ELSE filing_documents.converted_at END
                """,
                (
                    str(filing_id),
                    str(doc.get("doc_id") or "primary"),
                    str(doc.get("category") or "file_stamped"),
                    str(doc.get("title") or ""),
                    str(doc.get("filename") or ""),
                    str(doc.get("doc_status") or ""),
                    str(doc.get("local_path") or ""),
                    str(doc.get("sha256") or ""),
                    int(doc.get("size_bytes") or 0),
                    str(doc.get("content_type") or ""),
                    str(doc.get("downloaded_at") or ""),
                    str(doc.get("markdown_path") or ""),
                    str(doc.get("manifest_path") or ""),
                    str(doc.get("markdown_sha256") or ""),
                    int(doc.get("page_count") or 0),
                    str(doc.get("stamp_summary") or ""),
                    int(doc.get("checkbox_count") or 0),
                    int(doc.get("checked_count") or 0),
                    str(doc.get("converter_engine") or ""),
                    str(doc.get("converted_at") or ""),
                ),
            )

    def upsert_eserve_events(self, filing_id: str, events: list[dict[str, Any]]) -> None:
        now = _now_iso()
        with self._connect() as conn:
            for ev in events:
                email = str(ev.get("recipient_email") or "").strip()
                if not email:
                    continue
                conn.execute(
                    """
                    INSERT INTO eserve_events (
                        filing_id, recipient_name, recipient_email, party_name, service_method,
                        status, sent_at, opened_at, is_opened, observed_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(filing_id, recipient_email, service_method) DO UPDATE SET
                        recipient_name=excluded.recipient_name,
                        party_name=excluded.party_name,
                        status=excluded.status,
                        sent_at=CASE WHEN excluded.sent_at != '' THEN excluded.sent_at ELSE eserve_events.sent_at END,
                        opened_at=CASE WHEN excluded.opened_at != '' THEN excluded.opened_at ELSE eserve_events.opened_at END,
                        is_opened=MAX(eserve_events.is_opened, excluded.is_opened),
                        observed_at=excluded.observed_at
                    """,
                    (
                        str(filing_id),
                        str(ev.get("recipient_name") or ""),
                        email,
                        str(ev.get("party_name") or ""),
                        str(ev.get("service_method") or "eService"),
                        str(ev.get("status") or ""),
                        str(ev.get("sent_at") or ""),
                        str(ev.get("opened_at") or ""),
                        1 if ev.get("is_opened") else 0,
                        now,
                    ),
                )

    def upsert_drafts(
        self,
        drafts: list[dict[str, Any]],
        *,
        account_alias: str = "default",
        portal_code: str = "truefiling",
    ) -> int:
        now = _now_iso()
        count = 0
        with self._connect() as conn:
            for d in drafts:
                did = str(d.get("draft_id") or "").strip()
                if not did:
                    continue
                conn.execute(
                    """
                    INSERT INTO drafts (
                        draft_id, account_alias, portal_code, court_id, court_name, case_number,
                        case_title, description, filed_for, created_at, updated_at, last_synced_at, raw_json
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(draft_id) DO UPDATE SET
                        court_name=excluded.court_name,
                        case_number=excluded.case_number,
                        case_title=excluded.case_title,
                        description=excluded.description,
                        updated_at=excluded.updated_at,
                        last_synced_at=excluded.last_synced_at,
                        raw_json=excluded.raw_json
                    """,
                    (
                        did,
                        account_alias,
                        portal_code,
                        str(d.get("court_id") or ""),
                        str(d.get("court_name") or ""),
                        str(d.get("case_number") or ""),
                        str(d.get("case_title") or ""),
                        str(d.get("description") or ""),
                        str(d.get("filed_for") or ""),
                        str(d.get("created_at") or ""),
                        str(d.get("updated_at") or ""),
                        now,
                        json.dumps(d.get("raw") or d, default=str),
                    ),
                )
                count += 1
        return count

    def upsert_register_of_actions(
        self,
        entries: list[dict[str, Any]],
        *,
        account_alias: str = "default",
        portal_code: str = "truefiling",
        court_id: str = "",
        case_number: str = "",
        efsp_case_id: str = "",
        efm_case_id: str = "",
    ) -> int:
        now = _now_iso()
        count = 0
        with self._connect() as conn:
            for e in entries:
                eid = str(e.get("entry_id") or "").strip()
                if not eid:
                    continue
                uid = f"{portal_code}:{case_number or efsp_case_id}:{eid}"
                conn.execute(
                    """
                    INSERT INTO register_of_actions (
                        roa_uid, account_alias, portal_code, court_id, case_number, efsp_case_id,
                        efm_case_id, entry_id, action_date, action_type, description, author,
                        comments, document_id, last_synced_at, raw_json
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(roa_uid) DO UPDATE SET
                        action_date=excluded.action_date,
                        action_type=excluded.action_type,
                        description=excluded.description,
                        author=excluded.author,
                        comments=excluded.comments,
                        document_id=excluded.document_id,
                        last_synced_at=excluded.last_synced_at,
                        raw_json=excluded.raw_json
                    """,
                    (
                        uid,
                        account_alias,
                        portal_code,
                        court_id,
                        case_number,
                        efsp_case_id,
                        efm_case_id,
                        eid,
                        str(e.get("action_date") or ""),
                        str(e.get("action_type") or ""),
                        str(e.get("description") or ""),
                        str(e.get("author") or ""),
                        str(e.get("comments") or ""),
                        str(e.get("document_id") or ""),
                        now,
                        json.dumps(e.get("raw") or e, default=str),
                    ),
                )
                count += 1
        return count

    def upsert_favorite_cases(
        self,
        cases: list[dict[str, Any]],
        *,
        account_alias: str = "default",
        portal_code: str = "truefiling",
    ) -> int:
        now = _now_iso()
        count = 0
        with self._connect() as conn:
            for c in cases:
                cnum = str(c.get("case_number") or "")
                cid = str(c.get("efsp_case_id") or c.get("efm_case_id") or cnum)
                if not cid:
                    continue
                uid = f"{account_alias}:{portal_code}:{cid}"
                conn.execute(
                    """
                    INSERT INTO favorite_cases (
                        case_uid, account_alias, portal_code, favorite_id, efsp_case_id, efm_case_id,
                        case_tracking_id, case_docket_id, court_id, court_name, case_number,
                        case_title, case_type, case_status, filing_date, last_synced_at, raw_json
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(case_uid) DO UPDATE SET
                        court_name=excluded.court_name,
                        case_number=excluded.case_number,
                        case_title=excluded.case_title,
                        case_type=excluded.case_type,
                        case_status=excluded.case_status,
                        last_synced_at=excluded.last_synced_at,
                        raw_json=excluded.raw_json
                    """,
                    (
                        uid,
                        account_alias,
                        portal_code,
                        str(c.get("favorite_id") or ""),
                        str(c.get("efsp_case_id") or ""),
                        str(c.get("efm_case_id") or ""),
                        str(c.get("case_tracking_id") or ""),
                        str(c.get("case_docket_id") or ""),
                        str(c.get("court_id") or ""),
                        str(c.get("court_name") or ""),
                        cnum,
                        str(c.get("case_title") or ""),
                        str(c.get("case_type") or ""),
                        str(c.get("case_status") or ""),
                        str(c.get("filing_date") or ""),
                        now,
                        json.dumps(c.get("raw") or c, default=str),
                    ),
                )
                count += 1
        return count

    def upsert_connections(
        self,
        conns: list[dict[str, Any]],
        *,
        account_alias: str = "default",
        portal_code: str = "truefiling",
    ) -> int:
        now = _now_iso()
        count = 0
        with self._connect() as conn:
            for c in conns:
                cid = str(c.get("connection_id") or c.get("email") or "").strip()
                if not cid:
                    continue
                uid = f"{account_alias}:{portal_code}:{cid}"
                conn.execute(
                    """
                    INSERT INTO connections (
                        connection_uid, account_alias, portal_code, connection_id, user_id,
                        full_name, email, role, status, can_file_on_behalf, receive_cc,
                        receive_service_copy, last_synced_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(connection_uid) DO UPDATE SET
                        full_name=excluded.full_name,
                        email=excluded.email,
                        role=excluded.role,
                        status=excluded.status,
                        can_file_on_behalf=excluded.can_file_on_behalf,
                        receive_cc=excluded.receive_cc,
                        receive_service_copy=excluded.receive_service_copy,
                        last_synced_at=excluded.last_synced_at
                    """,
                    (
                        uid,
                        account_alias,
                        portal_code,
                        cid,
                        str(c.get("user_id") or ""),
                        str(c.get("full_name") or ""),
                        str(c.get("email") or ""),
                        str(c.get("role") or ""),
                        str(c.get("status") or ""),
                        1 if c.get("can_file_on_behalf") else 0,
                        1 if c.get("receive_cc") else 0,
                        1 if c.get("receive_service_copy") else 0,
                        now,
                    ),
                )
                count += 1
        return count

    def upsert_payment_accounts(
        self,
        accounts: list[dict[str, Any]],
        *,
        account_alias: str = "default",
        portal_code: str = "truefiling",
    ) -> int:
        now = _now_iso()
        count = 0
        with self._connect() as conn:
            for a in accounts:
                aid = str(a.get("account_id") or a.get("name") or "").strip()
                if not aid:
                    continue
                uid = f"{account_alias}:{portal_code}:{aid}"
                conn.execute(
                    """
                    INSERT INTO payment_accounts (
                        account_uid, account_alias, portal_code, account_id, name, account_type,
                        card_type, last4, is_default, is_waiver, is_active, expiration, last_synced_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(account_uid) DO UPDATE SET
                        name=excluded.name,
                        account_type=excluded.account_type,
                        card_type=excluded.card_type,
                        last4=excluded.last4,
                        is_default=excluded.is_default,
                        is_waiver=excluded.is_waiver,
                        is_active=excluded.is_active,
                        expiration=excluded.expiration,
                        last_synced_at=excluded.last_synced_at
                    """,
                    (
                        uid,
                        account_alias,
                        portal_code,
                        aid,
                        str(a.get("name") or ""),
                        str(a.get("account_type") or ""),
                        str(a.get("card_type") or ""),
                        str(a.get("last4") or ""),
                        1 if a.get("is_default") else 0,
                        1 if a.get("is_waiver") else 0,
                        1 if a.get("is_active", True) else 0,
                        str(a.get("expiration") or ""),
                        now,
                    ),
                )
                count += 1
        return count

    def upsert_document_pages(
        self,
        *,
        filing_id: str,
        doc_id: str,
        category: str,
        case_number: str,
        pages: list[dict[str, Any]],
        markdown_path: str = "",
    ) -> int:
        now = _now_iso()
        count = 0
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM document_pages_fts WHERE filing_id = ? AND doc_id = ?",
                (str(filing_id), str(doc_id)),
            )
            for p in pages:
                pno = int(p.get("page_number") or 0)
                if pno <= 0:
                    continue
                txt = str(p.get("text") or p.get("text_content") or "")
                stamp = str(p.get("stamp_text") or "")
                img = str(p.get("image_path") or "")
                conn.execute(
                    """
                    INSERT INTO document_pages (
                        filing_id, doc_id, category, case_number, page_number,
                        text_content, stamp_text, markdown_path, image_path, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(filing_id, doc_id, category, page_number) DO UPDATE SET
                        text_content=excluded.text_content,
                        stamp_text=excluded.stamp_text,
                        markdown_path=excluded.markdown_path,
                        image_path=excluded.image_path,
                        updated_at=excluded.updated_at
                    """,
                    (str(filing_id), str(doc_id), str(category), str(case_number), pno, txt, stamp, markdown_path, img, now),
                )
                conn.execute(
                    """
                    INSERT INTO document_pages_fts (
                        filing_id, doc_id, case_number, page_number, text_content, stamp_text
                    ) VALUES (?,?,?,?,?,?)
                    """,
                    (str(filing_id), str(doc_id), str(case_number), str(pno), txt, stamp),
                )
                count += 1
        return count

    # --- Queries ---

    def list_filings(
        self,
        *,
        account_alias: str = "",
        portal_code: str = "",
        case_number: str = "",
        status: str = "",
        urgent_only: bool = False,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        args: list[Any] = []
        if account_alias:
            clauses.append("account_alias = ?")
            args.append(account_alias)
        if portal_code:
            clauses.append("portal_code = ?")
            args.append(portal_code)
        if case_number:
            clauses.append("LOWER(case_number) LIKE ?")
            args.append(f"%{case_number.lower()}%")
        if status:
            clauses.append("LOWER(status) LIKE ?")
            args.append(f"%{status.lower()}%")
        if urgent_only:
            placeholders = ",".join("?" for _ in URGENT_STATUSES)
            clauses.append(f"(status IN ({placeholders}) OR is_returned = 1)")
            args.extend(sorted(URGENT_STATUSES))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM filings {where} ORDER BY submitted_at DESC, last_synced_at DESC LIMIT ?"
        args.append(max(1, int(limit)))
        with self._connect() as conn:
            rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
        for r in rows:
            r.pop("raw_json", None)
        return rows

    def get_filing(self, filing_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM filings WHERE filing_id = ?", (str(filing_id),)).fetchone()
            if not row:
                return None
            out = dict(row)
            out.pop("raw_json", None)
            out["documents"] = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM filing_documents WHERE filing_id = ? ORDER BY id ASC",
                    (str(filing_id),),
                ).fetchall()
            ]
            out["status_history"] = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM filing_status_history WHERE filing_id = ? ORDER BY id DESC",
                    (str(filing_id),),
                ).fetchall()
            ]
            out["eserve_events"] = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM eserve_events WHERE filing_id = ? ORDER BY id ASC",
                    (str(filing_id),),
                ).fetchall()
            ]
            return out

    def list_returned_bundles(self, *, account_alias: str = "", limit: int = 50) -> list[dict[str, Any]]:
        sql = "SELECT * FROM returned_bundles"
        args: list[Any] = []
        if account_alias:
            sql += " WHERE account_alias = ?"
            args.append(account_alias)
        sql += " ORDER BY returned_at DESC, last_synced_at DESC LIMIT ?"
        args.append(max(1, int(limit)))
        with self._connect() as conn:
            rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
        for r in rows:
            r.pop("raw_json", None)
        return rows

    def list_drafts(self, *, account_alias: str = "", limit: int = 100) -> list[dict[str, Any]]:
        sql = "SELECT * FROM drafts"
        args: list[Any] = []
        if account_alias:
            sql += " WHERE account_alias = ?"
            args.append(account_alias)
        sql += " ORDER BY updated_at DESC, last_synced_at DESC LIMIT ?"
        args.append(max(1, int(limit)))
        with self._connect() as conn:
            rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
        for r in rows:
            r.pop("raw_json", None)
        return rows

    def list_register_of_actions(self, *, case_number: str = "", limit: int = 200) -> list[dict[str, Any]]:
        sql = "SELECT * FROM register_of_actions"
        args: list[Any] = []
        if case_number:
            sql += " WHERE LOWER(case_number) LIKE ?"
            args.append(f"%{case_number.lower()}%")
        sql += " ORDER BY action_date DESC, entry_id DESC LIMIT ?"
        args.append(max(1, int(limit)))
        with self._connect() as conn:
            rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
        for r in rows:
            r.pop("raw_json", None)
        return rows

    def list_favorite_cases(self, *, account_alias: str = "", limit: int = 100) -> list[dict[str, Any]]:
        sql = "SELECT * FROM favorite_cases"
        args: list[Any] = []
        if account_alias:
            sql += " WHERE account_alias = ?"
            args.append(account_alias)
        sql += " ORDER BY case_number ASC LIMIT ?"
        args.append(max(1, int(limit)))
        with self._connect() as conn:
            rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
        for r in rows:
            r.pop("raw_json", None)
        return rows

    def list_connections(self, *, account_alias: str = "") -> list[dict[str, Any]]:
        sql = "SELECT * FROM connections"
        args: list[Any] = []
        if account_alias:
            sql += " WHERE account_alias = ?"
            args.append(account_alias)
        sql += " ORDER BY full_name ASC"
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]

    def list_payment_accounts(self, *, account_alias: str = "") -> list[dict[str, Any]]:
        sql = "SELECT * FROM payment_accounts"
        args: list[Any] = []
        if account_alias:
            sql += " WHERE account_alias = ?"
            args.append(account_alias)
        sql += " ORDER BY is_default DESC, name ASC"
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]

    def list_documents(self, *, case_number: str = "", limit: int = 500) -> list[dict[str, Any]]:
        sql = """
            SELECT d.*, f.case_number, f.case_title, f.court_name, f.status AS filing_status
            FROM filing_documents d
            LEFT JOIN filings f ON f.filing_id = d.filing_id
        """
        args: list[Any] = []
        if case_number:
            sql += " WHERE LOWER(COALESCE(f.case_number, '')) LIKE ?"
            args.append(f"%{case_number.lower()}%")
        sql += " ORDER BY d.id DESC LIMIT ?"
        args.append(max(1, int(limit)))
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]

    def search_docket(self, query: str, *, limit: int = 25) -> list[dict[str, Any]]:
        q = (query or "").strip()
        if not q:
            return self.list_filings(limit=limit)
        safe_q = re.sub(r'["\'\(\)\*]+', " ", q).strip()
        with self._connect() as conn:
            try:
                rows = conn.execute(
                    """
                    SELECT f.* FROM docket_fts
                    JOIN filings f ON f.filing_id = docket_fts.filing_id
                    WHERE docket_fts MATCH ?
                    ORDER BY rank LIMIT ?
                    """,
                    (safe_q, max(1, int(limit))),
                ).fetchall()
            except sqlite3.OperationalError:
                like = f"%{q.lower()}%"
                rows = conn.execute(
                    """
                    SELECT * FROM filings
                    WHERE LOWER(case_number) LIKE ? OR LOWER(case_title) LIKE ?
                       OR LOWER(document_title) LIKE ? OR LOWER(clerk_comments) LIKE ?
                    ORDER BY submitted_at DESC LIMIT ?
                    """,
                    (like, like, like, like, max(1, int(limit))),
                ).fetchall()
        out = [dict(r) for r in rows]
        for r in out:
            r.pop("raw_json", None)
        return out

    def search_document_pages(self, query: str, *, case_number: str = "", limit: int = 30) -> list[dict[str, Any]]:
        q = (query or "").strip()
        if not q:
            return []
        safe_q = re.sub(r'["\'\(\)\*]+', " ", q).strip()
        with self._connect() as conn:
            try:
                sql = """
                    SELECT p.filing_id, p.doc_id, p.category, p.case_number, p.page_number,
                           p.text_content, p.stamp_text, p.markdown_path, p.image_path,
                           bm25(document_pages_fts) AS bm25_score
                    FROM document_pages_fts
                    JOIN document_pages p
                      ON p.filing_id = document_pages_fts.filing_id
                     AND p.doc_id = document_pages_fts.doc_id
                     AND CAST(p.page_number AS TEXT) = document_pages_fts.page_number
                    WHERE document_pages_fts MATCH ?
                """
                args: list[Any] = [safe_q]
                if case_number:
                    sql += " AND LOWER(p.case_number) LIKE ?"
                    args.append(f"%{case_number.lower()}%")
                sql += " ORDER BY bm25_score ASC LIMIT ?"
                args.append(max(1, int(limit)))
                return [dict(r) for r in conn.execute(sql, args).fetchall()]
            except sqlite3.OperationalError:
                like = f"%{q.lower()}%"
                return [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT filing_id, doc_id, category, case_number, page_number,
                               text_content, stamp_text, markdown_path, image_path, 0.0 AS bm25_score
                        FROM document_pages
                        WHERE LOWER(text_content) LIKE ? OR LOWER(stamp_text) LIKE ?
                        LIMIT ?
                        """,
                        (like, like, max(1, int(limit))),
                    ).fetchall()
                ]

    def billing_summary(self, *, case_number: str = "") -> dict[str, Any]:
        clauses = []
        args: list[Any] = []
        if case_number:
            clauses.append("LOWER(case_number) LIKE ?")
            args.append(f"%{case_number.lower()}%")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            row = conn.execute(
                f"""
                SELECT COUNT(*) AS filing_count,
                       SUM(COALESCE(fees_total, 0.0)) AS total_fees_usd,
                       SUM(CASE WHEN fee_waiver = 1 THEN 1 ELSE 0 END) AS waiver_count
                FROM filings {where}
                """,
                args,
            ).fetchone()
            by_case = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT case_number, COUNT(*) AS filings, SUM(COALESCE(fees_total, 0.0)) AS fees_usd,
                           SUM(CASE WHEN fee_waiver = 1 THEN 1 ELSE 0 END) AS waivers
                    FROM filings {where}
                    GROUP BY case_number ORDER BY fees_usd DESC
                    """,
                    args,
                ).fetchall()
            ]
        return {
            "filing_count": int(row["filing_count"] or 0),
            "total_fees_usd": round(float(row["total_fees_usd"] or 0.0), 2),
            "waiver_count": int(row["waiver_count"] or 0),
            "by_case": by_case,
        }

    def stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            def _cnt(tbl: str) -> int:
                return int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])

            placeholders = ",".join("?" for _ in URGENT_STATUSES)
            urgent = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM filings WHERE status IN ({placeholders}) OR is_returned = 1",
                    sorted(URGENT_STATUSES),
                ).fetchone()[0]
            )
            converted = int(
                conn.execute("SELECT COUNT(*) FROM filing_documents WHERE markdown_path != ''").fetchone()[0]
            )
        return {
            "filings": _cnt("filings"),
            "urgent_or_returned": urgent,
            "returned_bundles": _cnt("returned_bundles"),
            "documents": _cnt("filing_documents"),
            "converted_markdown": converted,
            "indexed_pages": _cnt("document_pages"),
            "drafts": _cnt("drafts"),
            "register_of_actions": _cnt("register_of_actions"),
            "favorite_cases": _cnt("favorite_cases"),
            "connections": _cnt("connections"),
            "payment_accounts": _cnt("payment_accounts"),
            "db_path": str(self.db_path),
        }

    def export_docket(self, *, fmt: str = "markdown", case_number: str = "") -> dict[str, Any]:
        self.exports_dir.mkdir(parents=True, exist_ok=True)
        filings = self.list_filings(case_number=case_number, limit=1000)
        ts = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")
        slug = _safe_slug(case_number, fallback="all_cases")
        fmt_l = (fmt or "markdown").strip().lower()

        if fmt_l == "json":
            out = self.exports_dir / f"truefiling_docket_{slug}_{ts}.json"
            out.write_text(json.dumps({"exported_at": _now_iso(), "filings": filings}, indent=2), encoding="utf-8")
        elif fmt_l == "csv":
            out = self.exports_dir / f"truefiling_docket_{slug}_{ts}.csv"
            cols = [
                "filing_id", "bundle_id", "portal_code", "court_name", "case_number", "case_title",
                "document_title", "status", "submitted_at", "fees_total", "fee_waiver", "clerk_comments",
            ]
            with out.open("w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
                w.writeheader()
                for f in filings:
                    w.writerow(f)
        else:
            out = self.exports_dir / f"truefiling_docket_{slug}_{ts}.md"
            lines = [
                f"# TrueFiling Docket Export ({case_number or 'All Cases'})",
                f"_Exported: {_now_iso()} · Filings: {len(filings)}_",
                "",
                "| Filing ID | Case | Court | Document | Status | Submitted | Fees | Clerk Comments |",
                "|---|---|---|---|---|---|---|---|",
            ]
            for f in filings:
                fees = f"${f['fees_total']:.2f}" if isinstance(f.get("fees_total"), (int, float)) else ("Waiver" if f.get("fee_waiver") else "—")
                comments = str(f.get("clerk_comments") or "").replace("|", "/").replace("\n", " ")
                lines.append(
                    f"| `{f.get('filing_id','')}` | {f.get('case_number','')} | {f.get('court_name','')} | "
                    f"{f.get('document_title','')} | **{f.get('status','')}** | {f.get('submitted_at','')} | {fees} | {comments} |"
                )
            out.write_text("\n".join(lines) + "\n", encoding="utf-8")

        return {
            "exported": True,
            "format": fmt_l,
            "count": len(filings),
            "path": str(out),
        }
