---
name: roshi-truefiling-mcp
description: >-
  Manage multi-portal ImageSoft TrueFiling 3.0 (tf3.truefiling.com for California Supreme Court &
  Courts of Appeal, Georgia Probate, Ohio; mifile.courts.michigan.gov for Michigan MiFILE; or
  custom TrueFiling 3.0 URLs) court eFiling, eService, Register of Actions, returned-bundle
  refiling, clerk rejection monitoring, delegated Connections, fee estimation & fee waivers,
  local court PDF-to-Markdown OCR, calibrated Decisions search, and a SHA-256 file-stamped
  conformed-copy SQLite FTS5 vault. Use when the user asks to connect TrueFiling or MiFILE,
  monitor appellate/trial filings or returned bundles, fetch a case's Register of Actions, download
  file-stamped copies, or prepare/draft TrueFiling bundles and eService.
---

# Roshi's TrueFiling MCP

## Core Workflow

1. **Authenticate safely (multi-portal TrueFiling 3.0)**:
   - Check status with `truefiling_doctor`, `list_portals`, or `list_accounts`.
   - Choose a portal preset (`truefiling`, `california`, `michigan`/`mifile`, `georgia`, `ohio`, or any custom TrueFiling 3.0 URL).
   - Connect via live Chrome profile / TWiN's Bridge: `connect_account(account=..., portal="california", mode="live")` or `open_account_setup(...)`. Never bypass Cloudflare Turnstile.
2. **Monitor dockets, clerk returns, Register of Actions & file-stamped copies**:
   - Call `sync_docket(download_stamped_docs=True)` to sync filings, bundles, returned bundles (`GetReturnedBundlesForUser`), drafts, favorite cases, Connections, masked payment accounts, and SHA-256 verified file-stamped copies.
   - Use `list_returned_bundles(refresh_live=True)` and `inspect_returned_bundle(returned_bundle_id)` to review exact clerk return comments and reassembly details.
   - Fetch live court dockets via `get_register_of_actions(efsp_case_id=..., efm_case_id=..., case_number=...)`.
   - Configure `manage_watch_rules(action="add", ...)` to route urgent clerk rejections/returns and filed-stamped arrivals to **Roshi's Agent Board** (`https://roshi.board.local/`) and **Roshi's Speech MCP** (`https://roshi.speech.local/`).
3. **Inspect courts, rules, cases, eService recipients & fee estimates**:
   - Call `list_courts(query=...)` and `lookup_court_filing_rules(court_id=...)` for live court policies, case types, service types, and clerk custom messages.
   - Search cases with `search_court_cases(...)`, check mandatory & optional eService recipients with `list_filing_recipients(...)`, and estimate fees with `estimate_filing_fees(...)`.
4. **Prepare & stage filing bundles safely (draft-first)**:
   - Always begin with `mode="dry_run"` (validates PDFs, SHA-256, 25 MB document / 50 MB bundle limits, and policy caps).
   - Pass `mode="save_draft", dry_run=False` to stage an incomplete draft in TrueFiling (`POST /filing/incompletefiling`) with zero fees charged.
   - Live submission requires explicit user confirmation (`mode="submit", dry_run=False, confirm_submit=True`) and opens the Turnstile-protected payment/review URL for direct human sign-off.
5. **Local Court PDF-to-Markdown OCR & Calibrated Decisions Search**:
   - Run `download_and_convert_docket(resource_profile="balanced")`, `convert_court_pdf(...)`, and `verify_markdown_vault(...)`.
   - Query every converted page locally with `decisions_search_documents(...)` (backed by Roshi Model Manager or zero-model BM25 fallback).
6. **Court-Clerk Sanctuary Studio PWA & Opt-In Intranet (LAN) Hosting**:
   - Open `https://roshi.truefiling.local/` via `open_dashboard()` or `manage_dashboard(action="start")`.
   - Defaults strictly to `local_only`. Toggle opt-in Bearer-authenticated LAN access via `manage_hosting(...)`.
