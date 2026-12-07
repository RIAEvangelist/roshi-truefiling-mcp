"""Defensive JSON & response parsers for ImageSoft TrueFiling 3.0 portal APIs.

Normalizes heterogeneous TrueFiling 3.0 DTOs (ASP.NET camelCase / PascalCase variants across
`tf3.truefiling.com`, `mifile.courts.michigan.gov`, and custom TrueFiling 3.0 deployments)
into clean, stable Python dicts for `vault.py`, `client.py`, `server.py`, and `dashboard.py`.
"""

from __future__ import annotations

from typing import Any


def _get(obj: dict[str, Any], *keys: str, default: Any = None) -> Any:
    """Case-insensitive / alias-tolerant dict lookup."""
    if not isinstance(obj, dict):
        return default
    for k in keys:
        if k in obj and obj[k] is not None:
            return obj[k]
    lower_map = {str(k).lower(): v for k, v in obj.items()}
    for k in keys:
        val = lower_map.get(k.lower())
        if val is not None:
            return val
    return default


def _str(obj: dict[str, Any], *keys: str, default: str = "") -> str:
    val = _get(obj, *keys, default=default)
    if val is None:
        return default
    return str(val).strip()


def _float(obj: dict[str, Any], *keys: str) -> float | None:
    val = _get(obj, *keys, default=None)
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _bool(obj: dict[str, Any], *keys: str, default: bool = False) -> bool:
    val = _get(obj, *keys, default=default)
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        return val.strip().lower() in ("true", "1", "yes", "y")
    return default


def _extract_list(payload: Any, *candidate_keys: str) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        for k in candidate_keys:
            val = _get(payload, k)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
        for k in ("data", "items", "results", "records", "filings", "bundles", "cases", "rows", "value"):
            val = _get(payload, k)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
    return []


def parse_current_user(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    first = _str(payload, "firstName", "first_name")
    last = _str(payload, "lastName", "last_name")
    full = _str(payload, "fullName", "full_name", "name", "displayName") or f"{first} {last}".strip()
    return {
        "user_id": _str(payload, "id", "userId", "user_id"),
        "email": _str(payload, "email", "emailAddress", "userName", "username"),
        "full_name": full,
        "first_name": first,
        "last_name": last,
        "bar_number": _str(payload, "barNumber", "attorneyBarNumber", "stateBarNumber"),
        "organization_id": _str(payload, "organizationId", "orgId", "firmId"),
        "organization_name": _str(payload, "organizationName", "firmName", "organization"),
        "is_attorney": _bool(payload, "isAttorney", "attorney"),
        "is_verified": _bool(payload, "emailConfirmed", "isVerified", default=True),
        "raw": payload,
    }


def parse_courts(payload: Any) -> list[dict[str, Any]]:
    rows = _extract_list(payload, "courts", "availableCourts")
    out: list[dict[str, Any]] = []
    for r in rows:
        cid = _str(r, "id", "courtId", "efspCourtId", "code")
        name = _str(r, "name", "courtName", "displayName", "description")
        if not (cid or name):
            continue
        out.append(
            {
                "court_id": cid or name,
                "name": name or cid,
                "description": _str(r, "description", "courtDescription", "fullName"),
                "state": _str(r, "state", "stateCode", "jurisdiction"),
                "court_group": _str(r, "courtGroupName", "courtGroup", "groupName"),
                "court_group_id": _str(r, "courtGroupId", "groupId"),
                "is_active": _bool(r, "isActive", "active", "enabled", default=True),
                "supports_bulk_filing": _bool(r, "supportsBulkFiling", "bulkFilingEnabled"),
                "raw": r,
            }
        )
    return out


def parse_filing_history(payload: Any) -> list[dict[str, Any]]:
    """Parse `GET /history/filings` or `GET /history/bundles` entries."""
    rows = _extract_list(payload, "filings", "bundles", "filingHistory", "bundleHistory")
    out: list[dict[str, Any]] = []
    for r in rows:
        filing_id = _str(r, "filingId", "id", "efspFilingId", "bundleId", "bundleIndex")
        bundle_id = _str(r, "bundleId", "bundleIndex", "filingBundleId", "batchId") or filing_id
        if not filing_id:
            continue
        court_obj = r.get("court") if isinstance(r.get("court"), dict) else {}
        case_obj = r.get("case") if isinstance(r.get("case"), dict) else {}
        status = _str(r, "status", "filingStatus", "statusName", "bundleStatus", "reviewStatus")
        clerk_comments = _str(
            r,
            "clerkComments",
            "reviewerComments",
            "rejectReason",
            "rejectionReason",
            "returnReason",
            "commentsFromCourt",
            "courtComments",
            "statusMessage",
        )
        out.append(
            {
                "filing_id": filing_id,
                "bundle_id": bundle_id,
                "bundle_index": _str(r, "bundleIndex", "bundleId"),
                "transaction_id": _str(r, "transactionId", "filingTransactionId", "orderId"),
                "court_id": _str(r, "courtId", "efspCourtId") or _str(court_obj, "id", "courtId"),
                "court_name": _str(r, "courtName", "courtDescription") or _str(court_obj, "name", "displayName"),
                "case_number": _str(r, "caseNumber", "docketNumber", "caseNo") or _str(case_obj, "caseNumber", "docketNumber"),
                "case_title": _str(r, "caseTitle", "caseName", "caseStyle", "caption") or _str(case_obj, "title", "caseTitle"),
                "efsp_case_id": _str(r, "efspCaseId", "caseId") or _str(case_obj, "efspCaseId", "id"),
                "efm_case_id": _str(r, "efmCaseId") or _str(case_obj, "efmCaseId"),
                "case_tracking_id": _str(r, "caseTrackingId") or _str(case_obj, "caseTrackingId"),
                "document_type": _str(r, "documentType", "filingType", "filingTypeName", "documentTypeName"),
                "document_title": _str(r, "documentTitle", "filingName", "title", "description", "fileName"),
                "status": status or "Submitted",
                "clerk_comments": clerk_comments,
                "filer_comments": _str(r, "filerComments", "commentsToCourt", "notes"),
                "filer_name": _str(r, "filerName", "filedByName", "filedForName", "attorneyName", "userName"),
                "filed_for": _str(r, "filedFor", "filedForName", "onBehalfOf"),
                "submitted_at": _str(r, "submittedDate", "dateSubmitted", "filingDate", "createdDate", "createdAt"),
                "status_at": _str(r, "statusDate", "reviewedDate", "updatedDate", "lastUpdated", "completedDate"),
                "fees_total": _float(r, "totalFee", "totalFees", "feeAmount", "amount", "feesTotal"),
                "fee_waiver": _bool(r, "feeWaiver", "isFeeWaiver", "hasFeeWaiver", "indigencyWaiver"),
                "has_stamped_copy": _bool(
                    r,
                    "hasStampedCopy",
                    "stampedCopyAvailable",
                    "hasFileStampedCopy",
                    "isStampedCopyAvailable",
                    default=status.lower() in ("accepted", "filed", "completed"),
                ),
                "has_proof_of_service": _bool(r, "hasProofOfService", "proofOfServiceAvailable"),
                "is_returned": _bool(r, "isReturned", "canResubmit", "isReturnedBundle")
                or status.lower() in ("returned", "returned for correction", "rejected"),
                "returned_bundle_id": _str(r, "returnedBundleId", "returnedId"),
                "raw": r,
            }
        )
    return out


def parse_filing_details(payload: Any) -> dict[str, Any]:
    """Parse `GET /court/{courtId}/filing/{filingId}/details` or `/history/bundle?bundleIndex=...`."""
    if not isinstance(payload, dict):
        return {}
    base = parse_filing_history([payload])
    summary = base[0] if base else {}

    docs: list[dict[str, Any]] = []
    raw_docs = _extract_list(payload, "documents", "filingDocuments", "attachments", "files")
    for idx, d in enumerate(raw_docs):
        doc_id = _str(d, "documentId", "id", "fileId", "filePointer") or f"doc_{idx + 1}"
        docs.append(
            {
                "doc_id": doc_id,
                "title": _str(d, "title", "documentTitle", "description", "documentType"),
                "filename": _str(d, "fileName", "filename", "originalFileName", "name") or f"{doc_id}.pdf",
                "document_type": _str(d, "documentType", "documentTypeName", "type"),
                "category": _str(d, "category", "documentCategory") or "filing",
                "file_pointer": _str(d, "filePointer", "blobPointer", "storagePointer"),
                "transaction_id": _str(d, "transactionId") or summary.get("transaction_id", ""),
                "has_stamped_copy": _bool(d, "hasStampedCopy", "stampedCopyAvailable", default=True),
                "status": _str(d, "status", "reviewStatus") or summary.get("status", ""),
                "clerk_comments": _str(d, "clerkComments", "reviewerComments", "rejectReason", "returnReason"),
                "raw": d,
            }
        )

    recipients: list[dict[str, Any]] = []
    raw_recips = _extract_list(payload, "serviceRecipients", "eserviceRecipients", "recipients", "servedParties", "notifications")
    for s in raw_recips:
        email = _str(s, "email", "emailAddress", "recipientEmail")
        name = _str(s, "name", "recipientName", "fullName", "contactName")
        if not (email or name):
            continue
        recipients.append(
            {
                "recipient_name": name,
                "recipient_email": email,
                "party_name": _str(s, "partyName", "associatedParty", "representing"),
                "service_method": _str(s, "serviceType", "serviceMethod", "deliveryMethod") or "eService",
                "status": _str(s, "status", "deliveryStatus", "emailStatus") or "Served",
                "sent_at": _str(s, "sentDate", "servedDate", "sentAt", "timestamp"),
                "opened_at": _str(s, "openedDate", "viewedDate", "openedAt"),
                "is_opened": _bool(s, "isOpened", "opened", "viewed"),
            }
        )

    return {
        "filing": summary,
        "documents": docs,
        "service_recipients": recipients,
        "status_updates": _extract_list(payload, "statusUpdates", "statusHistory", "history", "events"),
        "raw": payload,
    }


def parse_returned_bundles(payload: Any) -> list[dict[str, Any]]:
    """Parse `GET /Bundle/GetReturnedBundlesForUser`."""
    rows = _extract_list(payload, "returnedBundles", "bundles")
    out: list[dict[str, Any]] = []
    for r in rows:
        rid = _str(r, "returnedBundleId", "id", "bundleId")
        if not rid:
            continue
        out.append(
            {
                "returned_bundle_id": rid,
                "original_bundle_id": _str(r, "originalBundleId", "bundleIndex", "filingBundleId"),
                "court_id": _str(r, "courtId", "efspCourtId"),
                "court_name": _str(r, "courtName", "courtDescription"),
                "case_number": _str(r, "caseNumber", "docketNumber"),
                "case_title": _str(r, "caseTitle", "caseName", "caption"),
                "status": _str(r, "status") or "Returned for Correction",
                "clerk_comments": _str(r, "clerkComments", "returnReason", "rejectReason", "comments"),
                "returned_at": _str(r, "returnedDate", "statusDate", "updatedDate", "createdDate"),
                "expiration_date": _str(r, "expirationDate", "dueDate", "gracePeriodExpiration"),
                "document_count": int(_get(r, "documentCount", "filingCount", default=0) or 0),
                "raw": r,
            }
        )
    return out


def parse_unsubmitted_drafts(payload: Any) -> list[dict[str, Any]]:
    """Parse `GET /history/unsubmitted`."""
    rows = _extract_list(payload, "unsubmittedFilings", "drafts", "incompleteFilings", "filings")
    out: list[dict[str, Any]] = []
    for r in rows:
        did = _str(r, "incompleteFilingId", "id", "filingId", "bundleId", "batchId")
        if not did:
            continue
        out.append(
            {
                "draft_id": did,
                "court_id": _str(r, "courtId", "efspCourtId"),
                "court_name": _str(r, "courtName", "courtDescription"),
                "case_number": _str(r, "caseNumber", "docketNumber"),
                "case_title": _str(r, "caseTitle", "caseName", "caption"),
                "description": _str(r, "description", "documentTitle", "filingName", "title"),
                "filed_for": _str(r, "filedForName", "filedFor", "userName"),
                "created_at": _str(r, "createdDate", "dateCreated", "createdAt"),
                "updated_at": _str(r, "updatedDate", "lastModified", "modifiedDate"),
                "raw": r,
            }
        )
    return out


def parse_cases(payload: Any) -> list[dict[str, Any]]:
    """Parse `/searchCases`, `/Favorites/GetFavoriteCases`, or `/Favorites/GetMyCases`."""
    rows = _extract_list(payload, "cases", "favoriteCases", "myCases", "caseList")
    out: list[dict[str, Any]] = []
    for r in rows:
        case_num = _str(r, "caseNumber", "docketNumber", "caseNo")
        efsp_id = _str(r, "efspCaseId", "caseId", "id")
        efm_id = _str(r, "efmCaseId", "externalCaseId")
        if not (case_num or efsp_id or efm_id):
            continue
        out.append(
            {
                "favorite_id": _str(r, "favoriteId", "favoriteCaseId"),
                "efsp_case_id": efsp_id,
                "efm_case_id": efm_id,
                "case_tracking_id": _str(r, "caseTrackingId", "trackingId"),
                "case_docket_id": _str(r, "caseDocketId", "docketId"),
                "court_id": _str(r, "courtId", "efspCourtId"),
                "court_name": _str(r, "courtName", "courtDescription"),
                "case_number": case_num,
                "case_title": _str(r, "caseTitle", "caseName", "title", "caseStyle", "caption"),
                "case_type": _str(r, "caseType", "caseTypeName", "caseCategory"),
                "case_status": _str(r, "caseStatus", "status"),
                "filing_date": _str(r, "filingDate", "openedDate", "createdDate"),
                "raw": r,
            }
        )
    return out


def parse_register_of_actions(payload: Any) -> list[dict[str, Any]]:
    """Parse `GET /api/registerofactions/{efspCaseId}/{efmCaseId}/{caseTrackingId}`."""
    rows = _extract_list(payload, "registerOfActions", "actions", "docketEntries", "entries")
    out: list[dict[str, Any]] = []
    for idx, r in enumerate(rows):
        entry_id = _str(r, "id", "actionId", "docketEntryId", "entryNumber") or str(idx + 1)
        out.append(
            {
                "entry_id": entry_id,
                "action_date": _str(r, "actionDate", "date", "filingDate", "eventDate", "entryDate"),
                "action_type": _str(r, "actionType", "eventType", "type", "code"),
                "description": _str(r, "description", "actionDescription", "text", "title"),
                "author": _str(r, "authorOfAction", "author", "filedBy", "party", "actor"),
                "comments": _str(r, "comments", "notes", "clerkNotes"),
                "document_id": _str(r, "documentId", "filePointer", "filingId"),
                "raw": r,
            }
        )
    return out


def parse_connections(payload: Any) -> list[dict[str, Any]]:
    """Parse `GET /connections` or `GET /allconnections`."""
    rows = _extract_list(payload, "connections", "userConnections")
    out: list[dict[str, Any]] = []
    for r in rows:
        cid = _str(r, "connectionId", "id", "userId")
        email = _str(r, "email", "emailAddress", "connectedUserEmail")
        name = _str(r, "name", "fullName", "connectedUserName", "displayName")
        if not (cid or email or name):
            continue
        out.append(
            {
                "connection_id": cid or email or name,
                "user_id": _str(r, "connectedUserId", "userId", "id"),
                "full_name": name,
                "email": email,
                "role": _str(r, "role", "roleName", "connectionType"),
                "status": _str(r, "status") or "Active",
                "can_file_on_behalf": _bool(r, "canFileOnBehalf", "allowFiling", "filePermission"),
                "receive_cc": _bool(r, "receiveCC", "isCcEnabled", "cc"),
                "receive_service_copy": _bool(r, "receiveServiceCopy", "serviceCopy"),
                "raw": r,
            }
        )
    return out


def parse_payment_accounts(payload: Any) -> list[dict[str, Any]]:
    """Parse `GET /api/payment/getpaymentaccounts` or `/api/payment/getall` (strictly masked last4)."""
    rows = _extract_list(payload, "paymentAccounts", "accounts")
    out: list[dict[str, Any]] = []
    for r in rows:
        pid = _str(r, "accountId", "id", "paymentAccountId")
        name = _str(r, "name", "nickname", "accountName", "description")
        if not (pid or name):
            continue
        raw_last4 = _str(r, "last4", "lastFour", "accountNumberLast4", "maskedNumber")
        digits = "".join(ch for ch in raw_last4 if ch.isdigit())
        last4 = digits[-4:] if digits else ""
        acct_type = _str(r, "accountType", "paymentType", "type", "cardType")
        is_waiver = _bool(r, "isFeeWaiver", "isWaiver") or "waiver" in (acct_type + " " + name).lower()
        out.append(
            {
                "account_id": pid or name,
                "name": name or acct_type or "Payment Account",
                "account_type": acct_type,
                "card_type": _str(r, "cardType", "brand"),
                "last4": last4,
                "is_default": _bool(r, "isDefault", "default"),
                "is_waiver": is_waiver,
                "is_active": _bool(r, "isActive", "active", default=True),
                "expiration": _str(r, "expiration", "expirationDate"),
            }
        )
    return out


def parse_filing_recipients(payload: Any) -> list[dict[str, Any]]:
    """Parse `GET /filing/getFilingRecipients`."""
    rows = _extract_list(payload, "recipients", "filingRecipients", "serviceContacts", "contacts")
    out: list[dict[str, Any]] = []
    for r in rows:
        email = _str(r, "email", "emailAddress")
        name = _str(r, "name", "fullName", "contactName", "displayName")
        if not (email or name):
            continue
        out.append(
            {
                "contact_id": _str(r, "id", "contactId", "userId") or email or name,
                "full_name": name,
                "email": email,
                "party_name": _str(r, "partyName", "representing", "partyRole"),
                "organization": _str(r, "organizationName", "firmName"),
                "service_type": _str(r, "defaultServiceType", "serviceType") or "eService",
                "can_eserve": _bool(r, "canEServe", "isEServiceEligible", "electronicService", default=True),
                "is_court_contact": _bool(r, "isCourtContact", "isMandatory"),
            }
        )
    return out


def parse_transactions(payload: Any) -> list[dict[str, Any]]:
    """Parse `GET /api/payment/transactionsView`."""
    rows = _extract_list(payload, "transactions", "items")
    out: list[dict[str, Any]] = []
    for r in rows:
        tid = _str(r, "transactionId", "id", "referenceNumber")
        if not tid:
            continue
        out.append(
            {
                "transaction_id": tid,
                "filing_id": _str(r, "filingId", "bundleId"),
                "case_number": _str(r, "caseNumber"),
                "court_name": _str(r, "courtName"),
                "amount": _float(r, "amount", "totalAmount", "total"),
                "status": _str(r, "status", "transactionStatus"),
                "payment_method": _str(r, "paymentAccountName", "paymentMethod", "cardType"),
                "transaction_date": _str(r, "transactionDate", "date", "createdDate"),
            }
        )
    return out
