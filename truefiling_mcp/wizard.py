"""Draft-first TrueFiling 3.0 Filing Bundle, eService & Returned-Bundle Reassembly Wizard.

SAFETY CONTRACT:
- Every filing/eService/refiling method defaults strictly to `mode="dry_run"`.
- `mode="dry_run"` validates local documents (existence, SHA-256, allowed extensions, 25 MB doc /
  50 MB bundle limits) and policy guardrails with ZERO TrueFiling writes or charges.
- `mode="save_draft"` (with `dry_run=False`) stages an incomplete draft bundle in TrueFiling
  (`POST /filing/incompletefiling`) — zero fees charged, zero court submission.
- `mode="submit"` requires ALL THREE of: `mode="submit"`, `dry_run=False`, AND `confirm_submit=True`,
  plus passing `policy.assert_can_submit(estimated_fee_usd)`. Because TrueFiling 3.0 protects live
  `/filing/submit` with Cloudflare Turnstile (`CF-Turnstile-Response`), live submission opens the
  staged draft in the user's real browser so the user reviews fees and completes Turnstile directly
  — NEVER bypassing CAPTCHA/Turnstile.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path
from typing import Any

from .auth import AccountStore
from .client import TrueFilingClient, account_wizard_lock
from .config import (
    ALLOWED_UPLOAD_EXTENSIONS,
    DEFAULT_MAX_BUNDLE_BYTES,
    DEFAULT_MAX_DOCUMENT_BYTES,
    DEFAULT_VAULT_DIR,
)
from .policy import PolicyStore, PolicyViolationError


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def validate_local_documents(
    documents: list[dict[str, Any]],
    *,
    max_doc_bytes: int = DEFAULT_MAX_DOCUMENT_BYTES,
    max_bundle_bytes: int = DEFAULT_MAX_BUNDLE_BYTES,
) -> dict[str, Any]:
    """Validate local filing documents (path, extension, size, SHA-256) before any network call."""
    if not documents:
        raise ValueError("At least one document (`path`, `document_type`) is required.")
    validated: list[dict[str, Any]] = []
    total_bytes = 0
    warnings: list[str] = []

    for idx, doc in enumerate(documents):
        raw_path = str(doc.get("path") or doc.get("file_path") or "").strip()
        if not raw_path:
            raise ValueError(f"Document #{idx + 1} is missing required `path`.")
        p = Path(raw_path).expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Document #{idx + 1} not found: {p}")
        ext = p.suffix.lower()
        if ext not in ALLOWED_UPLOAD_EXTENSIONS:
            raise ValueError(
                f"Document '{p.name}' has unsupported extension '{ext}'. "
                f"TrueFiling accepts: {', '.join(sorted(ALLOWED_UPLOAD_EXTENSIONS))}."
            )
        size = p.stat().st_size
        if size <= 0:
            raise ValueError(f"Document '{p.name}' is empty (0 bytes).")
        if size > max_doc_bytes:
            raise ValueError(
                f"Document '{p.name}' ({size / (1024 * 1024):.2f} MB) exceeds TrueFiling "
                f"per-document limit ({max_doc_bytes / (1024 * 1024):.0f} MB)."
            )
        total_bytes += size
        if ext != ".pdf":
            warnings.append(f"Document '{p.name}' is '{ext}' (many appellate courts require text-searchable PDF/A).")

        h = hashlib.sha256()
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        validated.append(
            {
                "index": idx + 1,
                "path": str(p),
                "filename": p.name,
                "extension": ext,
                "size_bytes": size,
                "sha256": h.hexdigest(),
                "document_type": str(doc.get("document_type") or doc.get("filing_type") or "Filing Document"),
                "title": str(doc.get("title") or p.stem),
                "is_lead": bool(doc.get("is_lead", idx == 0)),
                "is_confidential": bool(doc.get("is_confidential", False)),
                "comments": str(doc.get("comments") or ""),
            }
        )

    if total_bytes > max_bundle_bytes:
        raise ValueError(
            f"Combined bundle size ({total_bytes / (1024 * 1024):.2f} MB) exceeds limit "
            f"({max_bundle_bytes / (1024 * 1024):.0f} MB)."
        )

    return {
        "valid": True,
        "document_count": len(validated),
        "total_bytes": total_bytes,
        "total_mb": round(total_bytes / (1024 * 1024), 2),
        "documents": validated,
        "warnings": warnings,
    }


class TrueFilingBundleWizard:
    """Draft-first TrueFiling 3.0 bundle preparation, fee estimation, draft staging & returned-bundle refiling."""

    def __init__(
        self,
        *,
        store: AccountStore | None = None,
        policy_store: PolicyStore | None = None,
        vault_dir: Path | None = None,
    ) -> None:
        self.store = store or AccountStore()
        self.policy_store = policy_store or PolicyStore(self.store.config_dir)
        self.vault_dir = Path(vault_dir or DEFAULT_VAULT_DIR)

    def _write_audit(self, label: str, payload: dict[str, Any]) -> str:
        audit_dir = self.vault_dir / "draft_audits"
        audit_dir.mkdir(parents=True, exist_ok=True)
        ts = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")
        out = audit_dir / f"{label}_{ts}.json"
        out.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")
        return str(out)

    def prepare_bundle(
        self,
        *,
        account: str = "",
        court_id: str,
        case_number: str = "",
        efm_case_id: str = "",
        filing_type: str = "eFile and eServe",
        documents: list[dict[str, Any]],
        service_recipients: list[dict[str, Any]] | None = None,
        payment_account_id: str = "",
        fee_waiver: bool = False,
        filer_comments: str = "",
        filed_for_user_id: str = "",
        mode: str = "dry_run",
        dry_run: bool = True,
        confirm_submit: bool = False,
        estimated_fee_usd: float | None = None,
    ) -> dict[str, Any]:
        """Validate, estimate fees, stage as a TrueFiling incomplete draft, or prepare human-reviewed submission."""
        policy = self.policy_store.load()
        alias = account or self.store.get_default_alias()
        prof = self.store.get_account(alias)
        policy.assert_allowed(account=prof.alias, portal=prof.portal_code, case_number=case_number)

        mode_l = (mode or "dry_run").strip().lower()
        if mode_l not in ("dry_run", "save_draft", "submit"):
            raise ValueError("`mode` must be one of: 'dry_run', 'save_draft', 'submit'.")
        if dry_run and mode_l != "dry_run":
            mode_l = "dry_run"

        doc_check = validate_local_documents(documents)
        recips = list(service_recipients or [])

        # Build canonical TrueFiling 3.0 incomplete-filing payload
        draft_model: dict[str, Any] = {
            "courtId": court_id,
            "caseNumber": case_number,
            "efmCaseId": efm_case_id,
            "filingType": filing_type,
            "feeWaiver": bool(fee_waiver),
            "paymentAccountId": payment_account_id,
            "filerComments": filer_comments,
            "filedForUserId": filed_for_user_id,
            "documents": [
                {
                    "fileName": d["filename"],
                    "documentType": d["document_type"],
                    "title": d["title"],
                    "isLead": d["is_lead"],
                    "isConfidential": d["is_confidential"],
                    "comments": d["comments"],
                    "sizeBytes": d["size_bytes"],
                }
                for d in doc_check["documents"]
            ],
            "serviceRecipients": recips,
        }

        result: dict[str, Any] = {
            "mode": mode_l,
            "dry_run": mode_l == "dry_run",
            "account": prof.alias,
            "portal": prof.portal_code,
            "court_id": court_id,
            "case_number": case_number,
            "filing_type": filing_type,
            "fee_waiver": bool(fee_waiver),
            "document_validation": doc_check,
            "service_recipient_count": len(recips),
            "submitted": False,
            "fees_charged": False,
            "checked_at": _now_iso(),
        }

        if mode_l == "dry_run":
            result["next_step"] = (
                "Validation passed with zero server mutations. Pass `mode='save_draft', dry_run=False` "
                "to stage this bundle as an incomplete TrueFiling draft (zero fees charged)."
            )
            result["audit_path"] = self._write_audit("dry_run_bundle", result)
            return result

        if mode_l == "save_draft":
            with account_wizard_lock(prof.alias):
                with TrueFilingClient(store=self.store, alias=prof.alias) as client:
                    draft_resp = client.save_incomplete_filing(draft_model)
                    draft_id = str(
                        draft_resp.get("id")
                        or draft_resp.get("incompleteFilingId")
                        or draft_resp.get("filingId")
                        or ""
                    )
                    fee_est: dict[str, Any] | None = None
                    try:
                        fee_est = client.estimate_fees(draft_model)
                    except Exception:
                        pass
            result["draft_saved"] = True
            result["incomplete_filing_id"] = draft_id
            result["draft_url"] = (
                f"{prof.portal_base_url}/filing/create/{draft_id}"
                if draft_id
                else f"{prof.portal_base_url}/filings"
            )
            result["fee_estimate"] = fee_est
            result["draft_response"] = draft_resp
            result["next_step"] = (
                "Draft saved in TrueFiling with zero fees charged. Review it in TrueFiling before submitting."
            )
            result["audit_path"] = self._write_audit(f"draft_{draft_id or 'bundle'}", result)
            return result

        # mode == "submit"
        if not confirm_submit:
            raise PolicyViolationError(
                "Live submission requires explicit `mode='submit'`, `dry_run=False`, AND `confirm_submit=True` "
                "after human review of court, case, documents, service recipients, and fee estimate."
            )
        policy.assert_can_submit(estimated_fee_usd=estimated_fee_usd)

        # Stage draft first, then direct human to complete Turnstile-protected final submission
        with account_wizard_lock(prof.alias):
            with TrueFilingClient(store=self.store, alias=prof.alias) as client:
                draft_resp = client.save_incomplete_filing(draft_model)
                draft_id = str(
                    draft_resp.get("id")
                    or draft_resp.get("incompleteFilingId")
                    or draft_resp.get("filingId")
                    or ""
                )
        review_url = (
            f"{prof.portal_base_url}/filing/create/payment/{draft_id}"
            if draft_id
            else f"{prof.portal_base_url}/filings"
        )
        result["draft_saved"] = True
        result["incomplete_filing_id"] = draft_id
        result["requires_human_turnstile_review"] = True
        result["review_and_submit_url"] = review_url
        result["message"] = (
            "TrueFiling 3.0 protects live `/filing/submit` with Cloudflare Turnstile (`CF-Turnstile-Response`). "
            "Your bundle has been staged safely as a draft; open `review_and_submit_url` in your browser "
            "to complete the Turnstile check and click Submit."
        )
        result["audit_path"] = self._write_audit(f"submit_staged_{draft_id or 'bundle'}", result)
        return result

    def inspect_returned_bundle(
        self,
        returned_bundle_id: str,
        *,
        account: str = "",
    ) -> dict[str, Any]:
        """Inspect a clerk-returned TrueFiling bundle (`GET /Bundle/GetReturnedBundleForAssembly/{id}`)."""
        policy = self.policy_store.load()
        alias = account or self.store.get_default_alias()
        prof = self.store.get_account(alias)
        policy.assert_allowed(account=prof.alias, portal=prof.portal_code)

        with TrueFilingClient(store=self.store, alias=prof.alias) as client:
            assembly = client.get_returned_bundle_for_assembly(returned_bundle_id)
        return {
            "account": prof.alias,
            "portal": prof.portal_code,
            "returned_bundle_id": str(returned_bundle_id),
            "assembly_url": f"{prof.portal_base_url}/Bundle/ReturnedBundleAssembly/{returned_bundle_id}",
            "assembly": policy.redact_obj(assembly),
            "checked_at": _now_iso(),
        }
