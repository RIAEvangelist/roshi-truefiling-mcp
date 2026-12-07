"""Direct fast JSON & binary HTTP client for ImageSoft TrueFiling 3.0 portals.

Uses verified live TrueFiling 3.0 endpoints (`tf3.truefiling.com`, `mifile.courts.michigan.gov`,
and custom TrueFiling 3.0 hosts), authenticating with DPAPI/0600-encrypted ASP.NET session cookies.

Verified endpoints:
  - Auth/Session:    GET /currentuser, /currentuserroles, /profile/get, /ping
  - Courts/Rules:    GET /allcourts, /allavailablecourts, /recentcourts/{n}, /courtinformation,
                     /getCourtPolicy/{courtId}, /getServiceTypes, /Court/{courtId}/CaseTypes
  - History/Bundles: GET /history/filings, /history/bundles, /history/bundle, /history/unsubmitted,
                     /Bundle/GetReturnedBundlesForUser, /Bundle/GetReturnedBundleForAssembly/{id}
  - Filing/Docs:     GET /court/{courtId}/filing/{filingId}/details,
                     /filing/{filingId}/download/stamped,
                     /court/{courtId}/filing/{filingId}/transaction/{txId}/filestampedcopy,
                     /filing/{filingId}/download,
                     /filing/{filingId}/proofofservice,
                     /court/{courtId}/filing/{filingId}/transaction/{txId}/paymentreceipt,
                     /filing/{filingId}/court/{courtName}/transaction/{txId}/rejectedreceipt,
                     POST /filing/StampedCopySearch, /filing/StampedCopySearchByCaseNumber,
                     /filing/DownloadStampedCopies
  - Cases & ROA:     POST /searchCases, GET /Favorites/GetFavoriteCases, /Favorites/GetMyCases,
                     GET /case/details/{courtId}/{efmCaseId},
                     GET /api/registerofactions/{efspCaseId}/{efmCaseId}/{caseTrackingId},
                     GET /caseactivity, /filing/getFilingRecipients, POST /Case/GetIndigencyStatusForFiler
  - Connections:     GET /connections, /allconnections, /connectionrequests
  - Payments/Fees:   GET /api/payment/getpaymentaccounts, /api/payment/transactionsView,
                     POST /filing/fees, /filing/validatebundle, /filing/incompletefiling
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import threading
import time
import urllib.parse
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import httpx

from .auth import AccountProfile, AccountStore, slugify_account
from .parsers import (
    parse_cases,
    parse_connections,
    parse_courts,
    parse_current_user,
    parse_filing_details,
    parse_filing_history,
    parse_filing_recipients,
    parse_payment_accounts,
    parse_register_of_actions,
    parse_returned_bundles,
    parse_transactions,
    parse_unsubmitted_drafts,
)

_ACCOUNT_LOCKS_GUARD = threading.Lock()
_ACCOUNT_LOCKS: dict[str, threading.RLock] = {}


@contextmanager
def account_wizard_lock(alias: str) -> Iterator[None]:
    """Serialize stateful browser/wizard operations for a single TrueFiling account."""
    slug = slugify_account(alias)
    with _ACCOUNT_LOCKS_GUARD:
        lock = _ACCOUNT_LOCKS.get(slug)
        if lock is None:
            lock = threading.RLock()
            _ACCOUNT_LOCKS[slug] = lock
    with lock:
        yield


class TrueFilingAuthError(PermissionError):
    """Raised when the TrueFiling session is missing or expired."""


class TrueFilingApiError(RuntimeError):
    """Raised when a TrueFiling 3.0 endpoint returns an unexpected error."""


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _extract_filename_from_cd(content_disposition: str, fallback: str) -> str:
    if content_disposition:
        m = re.search(r"filename\*=UTF-8''([^;]+)", content_disposition, flags=re.I)
        if m:
            return urllib.parse.unquote(m.group(1)).strip().strip('"')
        m2 = re.search(r'filename="?([^";]+)"?', content_disposition, flags=re.I)
        if m2:
            cand = m2.group(1).strip()
            if cand:
                return cand
    return fallback


class TrueFilingClient:
    """Fast httpx JSON + binary document client for any ImageSoft TrueFiling 3.0 portal."""

    def __init__(
        self,
        *,
        store: AccountStore | None = None,
        alias: str | None = None,
        auto_refresh: bool = True,
        timeout: float = 35.0,
    ) -> None:
        self.store = store or AccountStore()
        self.alias = slugify_account(alias or self.store.get_default_alias())
        self.profile: AccountProfile = self.store.get_account(self.alias)
        self.auto_refresh = auto_refresh
        self.timeout = timeout
        self._client = self._build_client()

    def _build_client(self) -> httpx.Client:
        bundle = self.store.load_session_bundle(self.alias)
        jar = httpx.Cookies()
        for c in bundle.get("cookies") or []:
            name = c.get("name")
            val = c.get("value")
            if not name or val is None:
                continue
            domain = c.get("domain") or self.profile.portal_host
            path = c.get("path") or "/"
            try:
                jar.set(name, str(val), domain=domain, path=path)
            except Exception:
                jar.set(name, str(val))
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
            "Referer": self.profile.dashboard_url,
            "Origin": self.profile.portal_origin,
            "X-Requested-With": "XMLHttpRequest",
        }
        return httpx.Client(
            cookies=jar,
            headers=headers,
            follow_redirects=False,
            timeout=self.timeout,
        )

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:
            pass

    def __enter__(self) -> "TrueFilingClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _persist_response_cookies(self) -> None:
        """Persist sliding ASP.NET session Set-Cookie updates back into the encrypted vault."""
        try:
            existing = self.store.load_session_bundle(self.alias)
            by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
            for c in existing.get("cookies") or []:
                key = (
                    str(c.get("domain") or self.profile.portal_host),
                    str(c.get("path") or "/"),
                    str(c.get("name") or ""),
                )
                by_key[key] = dict(c)
            changed = False
            for c in self._client.cookies.jar:
                dom = c.domain or self.profile.portal_host
                path = c.path or "/"
                key = (dom, path, c.name)
                prev = by_key.get(key)
                if not prev or prev.get("value") != c.value:
                    by_key[key] = {
                        "name": c.name,
                        "value": c.value,
                        "domain": dom,
                        "path": path,
                        "secure": bool(c.secure),
                        "expires": c.expires,
                    }
                    changed = True
            if changed:
                self.store.save_session_bundle(self.alias, cookies=list(by_key.values()))
        except Exception:
            pass

    def _is_auth_redirect(self, resp: httpx.Response) -> bool:
        if resp.status_code in (401, 403):
            return True
        if resp.status_code in (301, 302, 303, 307, 308):
            loc = (resp.headers.get("location") or "").lower()
            if any(k in loc for k in ("/login", "returnurl=", "signin", "account/login")):
                return True
        ct = (resp.headers.get("content-type") or "").lower()
        if "text/html" in ct:
            snippet = (resp.text[:1024] or "").lower()
            if 'id="loginform"' in snippet or "truefiling" in snippet and "log in" in snippet:
                return True
        return False

    def _try_silent_bridge_refresh(self) -> bool:
        """Attempt silent domain-scoped cookie refresh via TWiN's Bridge if connected."""
        try:
            from .twin_bridge_client import TwinBridgeClient, ensure_twin_bridge_session

            sess = ensure_twin_bridge_session(
                self.profile.dashboard_url,
                account_hint=self.profile.email or self.alias,
                mcp_id="roshi-truefiling-mcp",
                wake_if_closed=False,
            )
            if not sess:
                return False
            client = TwinBridgeClient(
                mcp_id="roshi-truefiling-mcp",
                session_id=str(sess.get("session_id") or ""),
                browser_id=str(sess.get("browser") or ""),
                profile_directory=str(sess.get("profile_directory") or ""),
                account_hint=self.profile.email or self.alias,
            )
            host = self.profile.portal_host
            root_dom = ".".join(host.split(".")[-2:]) if "." in host else host
            cookies = client.get_cookies(domains=[host, root_dom], urls=[self.profile.dashboard_url])
            if cookies:
                self.store.save_session_bundle(self.alias, cookies=cookies)
                self.close()
                self._client = self._build_client()
                return True
        except Exception:
            return False
        return False

    def _url(self, path: str) -> str:
        if path.startswith(("http://", "https://")):
            return path
        return f"{self.profile.portal_base_url.rstrip('/')}/{path.lstrip('/')}"

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        allow_retry: bool = True,
    ) -> Any:
        url = self._url(path)
        resp = self._client.request(method, url, params=params, json=json_body)
        if self._is_auth_redirect(resp):
            if allow_retry and self.auto_refresh and self._try_silent_bridge_refresh():
                return self._request_json(method, path, params=params, json_body=json_body, allow_retry=False)
            raise TrueFilingAuthError(
                f"TrueFiling session for '{self.alias}' ({self.profile.portal_code}) expired or is unauthenticated. "
                "Re-authenticate with `connect_account(account=..., mode='live')` or `open_account_setup`."
            )
        if resp.status_code >= 400:
            raise TrueFilingApiError(
                f"TrueFiling API {method} {path} failed with HTTP {resp.status_code}: {resp.text[:300]}"
            )
        self._persist_response_cookies()
        if not resp.content:
            return {}
        try:
            return resp.json()
        except Exception:
            return {"raw_text": resp.text}

    # --- Auth & Session ---

    def ping_session(self) -> dict[str, Any]:
        """Lightweight keep-alive ping (`GET /ping`) that keeps TrueFiling idle timeout reset."""
        url = self._url("/ping")
        resp = self._client.get(url)
        alive = resp.status_code == 200 and not self._is_auth_redirect(resp)
        if alive:
            self._persist_response_cookies()
        return {
            "alive": alive,
            "status_code": resp.status_code,
            "portal": self.profile.portal_code,
            "checked_at": _now_iso(),
        }

    def verify_session(self) -> dict[str, Any]:
        """Verify live session via `GET /currentuser` and refresh safe account profile metadata."""
        try:
            raw = self._request_json("GET", "/currentuser")
            if not isinstance(raw, dict) or (not raw.get("id") and not raw.get("email") and not raw.get("userName")):
                return {"authenticated": False, "portal": self.profile.portal_code, "error": "Empty user payload."}
            user = parse_current_user(raw)
            roles: list[str] = []
            try:
                raw_roles = self._request_json("GET", "/currentuserroles", allow_retry=False)
                if isinstance(raw_roles, list):
                    roles = [str(r.get("name") or r.get("roleName") or r) if isinstance(r, dict) else str(r) for r in raw_roles]
            except Exception:
                pass
            prof = self.store.get_account(self.alias)
            prof.user_id = user.get("user_id") or prof.user_id
            prof.email = user.get("email") or prof.email
            prof.full_name = user.get("full_name") or prof.full_name
            prof.bar_number = user.get("bar_number") or prof.bar_number
            prof.organization_id = user.get("organization_id") or prof.organization_id
            prof.organization_name = user.get("organization_name") or prof.organization_name
            prof.is_attorney = bool(user.get("is_attorney", prof.is_attorney))
            if roles:
                prof.roles = roles
            prof.last_verified_at = _now_iso()
            self.store.save_account(prof)
            self.profile = prof
            return {
                "authenticated": True,
                "portal": prof.portal_code,
                "user": {k: v for k, v in user.items() if k != "raw"},
                "roles": roles,
                "verified_at": prof.last_verified_at,
            }
        except TrueFilingAuthError as exc:
            return {"authenticated": False, "portal": self.profile.portal_code, "error": str(exc)}
        except Exception as exc:
            return {"authenticated": False, "portal": self.profile.portal_code, "error": str(exc)}

    # --- Courts, Rules & Configuration ---

    def list_courts(self, *, available_only: bool = True) -> list[dict[str, Any]]:
        path = "/allavailablecourts" if available_only else "/allcourts"
        return parse_courts(self._request_json("GET", path))

    def get_recent_courts(self, count: int = 10) -> list[dict[str, Any]]:
        return parse_courts(self._request_json("GET", f"/recentcourts/{max(1, int(count))}"))

    def get_court_info(self, court_id: str) -> dict[str, Any]:
        info = self._request_json("GET", "/courtinformation", params={"courtId": court_id})
        policy: Any = {}
        service_types: Any = []
        case_types: Any = []
        custom_messages: Any = []
        for attr, fn in (
            ("policy", lambda: self._request_json("GET", f"/getCourtPolicy/{urllib.parse.quote(str(court_id))}")),
            ("service_types", lambda: self._request_json("GET", "/getServiceTypes", params={"courtId": court_id})),
            ("case_types", lambda: self._request_json("GET", f"/Court/{urllib.parse.quote(str(court_id))}/CaseTypes")),
            ("custom_messages", lambda: self._request_json("GET", f"/Court/{urllib.parse.quote(str(court_id))}/CustomMessages")),
        ):
            try:
                val = fn()
                if attr == "policy":
                    policy = val
                elif attr == "service_types":
                    service_types = val
                elif attr == "case_types":
                    case_types = val
                elif attr == "custom_messages":
                    custom_messages = val
            except Exception:
                pass
        return {
            "court_id": str(court_id),
            "information": info,
            "policy": policy,
            "service_types": service_types,
            "case_types": case_types,
            "custom_messages": custom_messages,
        }

    def get_filing_configuration(self) -> dict[str, Any]:
        res = self._request_json("GET", "/filing/getconfiguration")
        return res if isinstance(res, dict) else {"configuration": res}

    def get_system_document_types(self) -> list[Any]:
        res = self._request_json("GET", "/getSystemDocumentTypeNames")
        return res if isinstance(res, list) else []

    # --- Filing History, Bundles, Drafts & Returned Bundles ---

    def _date_window(self, days_back: int = 180, start_date: str = "", end_date: str = "") -> tuple[str, str]:
        now = dt.datetime.now(dt.timezone.utc)
        end_iso = end_date.strip() if end_date.strip() else (now + dt.timedelta(days=1)).isoformat().replace("+00:00", "Z")
        if start_date.strip():
            start_iso = start_date.strip()
        else:
            start_iso = (now - dt.timedelta(days=max(1, int(days_back)))).isoformat().replace("+00:00", "Z")
        return start_iso, end_iso

    def get_filing_history(
        self,
        *,
        days_back: int = 180,
        start_date: str = "",
        end_date: str = "",
        show_connections: bool = True,
    ) -> list[dict[str, Any]]:
        s_iso, e_iso = self._date_window(days_back, start_date, end_date)
        raw = self._request_json(
            "GET",
            "/history/filings",
            params={
                "showConnections": str(bool(show_connections)).lower(),
                "startDate": s_iso,
                "endDate": e_iso,
                "_": str(int(time.time() * 1000)),
            },
        )
        return parse_filing_history(raw)

    def get_bundle_history(
        self,
        *,
        days_back: int = 180,
        start_date: str = "",
        end_date: str = "",
        show_connections: bool = True,
    ) -> list[dict[str, Any]]:
        s_iso, e_iso = self._date_window(days_back, start_date, end_date)
        raw = self._request_json(
            "GET",
            "/history/bundles",
            params={
                "showConnections": str(bool(show_connections)).lower(),
                "startDate": s_iso,
                "endDate": e_iso,
                "_": str(int(time.time() * 1000)),
            },
        )
        return parse_filing_history(raw)

    def get_single_bundle(self, bundle_index: str) -> dict[str, Any]:
        raw = self._request_json(
            "GET",
            "/history/bundle",
            params={"bundleIndex": str(bundle_index), "_": str(int(time.time() * 1000))},
        )
        return parse_filing_details(raw)

    def get_filing_details(self, court_id: str, filing_id: str) -> dict[str, Any]:
        if court_id:
            path = f"/court/{urllib.parse.quote(str(court_id))}/filing/{urllib.parse.quote(str(filing_id))}/details"
        else:
            path = f"/filing/{urllib.parse.quote(str(filing_id))}/details"
        raw = self._request_json("GET", path)
        return parse_filing_details(raw)

    def get_unsubmitted_drafts(
        self,
        *,
        days_back: int = 180,
        start_date: str = "",
        end_date: str = "",
        include_batches: bool = True,
    ) -> list[dict[str, Any]]:
        s_iso, e_iso = self._date_window(days_back, start_date, end_date)
        raw = self._request_json(
            "GET",
            "/history/unsubmitted",
            params={
                "startDate": s_iso,
                "endDate": e_iso,
                "includeBatches": str(bool(include_batches)).lower(),
                "_": str(int(time.time() * 1000)),
            },
        )
        return parse_unsubmitted_drafts(raw)

    def get_returned_bundles(self) -> list[dict[str, Any]]:
        raw = self._request_json("GET", "/Bundle/GetReturnedBundlesForUser")
        return parse_returned_bundles(raw)

    def get_returned_bundle_for_assembly(self, returned_bundle_id: str) -> dict[str, Any]:
        raw = self._request_json(
            "GET",
            f"/Bundle/GetReturnedBundleForAssembly/{urllib.parse.quote(str(returned_bundle_id))}",
        )
        return raw if isinstance(raw, dict) else {"returned_bundle": raw}

    # --- Cases, Register of Actions, Favorites & Recipients ---

    def search_cases(
        self,
        *,
        court_id: str,
        case_number: str = "",
        party_name: str = "",
        query: str = "",
    ) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {"courtId": court_id}
        if case_number:
            payload["caseNumber"] = case_number
        if party_name:
            payload["partyName"] = party_name
        if query:
            payload["searchText"] = query
        raw = self._request_json("POST", "/searchCases", json_body=payload)
        return parse_cases(raw)

    def get_favorite_cases(self) -> list[dict[str, Any]]:
        return parse_cases(self._request_json("GET", f"/Favorites/GetFavoriteCases?{int(time.time() * 1000)}"))

    def get_my_cases(
        self,
        *,
        page_number: int = 1,
        page_size: int = 50,
        search_criteria: str = "",
        sort_column: str = "CaseNumber",
        sort_direction: str = "asc",
    ) -> list[dict[str, Any]]:
        raw = self._request_json(
            "GET",
            "/Favorites/GetMyCases",
            params={
                "pageNumber": int(page_number),
                "pageSize": int(page_size),
                "sortColumn": sort_column,
                "sortDirection": sort_direction,
                "searchCriteria": search_criteria,
            },
        )
        return parse_cases(raw)

    def get_case_details(
        self,
        court_id: str,
        efm_case_id: str,
        *,
        case_docket_id: str = "",
        case_tracking_id: str = "",
    ) -> dict[str, Any]:
        path = f"/case/details/{urllib.parse.quote(str(court_id))}/{urllib.parse.quote(str(efm_case_id))}"
        raw = self._request_json(
            "GET",
            path,
            params={
                "caseDocketId": case_docket_id,
                "caseTrackingId": case_tracking_id,
                "_": str(int(time.time() * 1000)),
            },
        )
        return raw if isinstance(raw, dict) else {"case": raw}

    def get_register_of_actions(
        self,
        efsp_case_id: str,
        efm_case_id: str,
        case_tracking_id: str = "",
    ) -> list[dict[str, Any]]:
        path = (
            f"/api/registerofactions/{urllib.parse.quote(str(efsp_case_id))}/"
            f"{urllib.parse.quote(str(efm_case_id))}/{urllib.parse.quote(str(case_tracking_id))}"
        )
        raw = self._request_json("GET", path, params={"_": str(int(time.time() * 1000))})
        return parse_register_of_actions(raw)

    def get_case_activity(self, court_id: str, case_number: str) -> Any:
        return self._request_json(
            "GET",
            "/caseactivity",
            params={"courtId": court_id, "caseNumber": case_number},
        )

    def get_filing_recipients(
        self,
        case_id: str,
        court_id: str,
        *,
        incomplete_filing_id: str = "",
        filed_for_id: str = "",
        reporter_number: str = "",
    ) -> list[dict[str, Any]]:
        raw = self._request_json(
            "GET",
            "/filing/getFilingRecipients",
            params={
                "caseId": case_id,
                "courtId": court_id,
                "incompleteFilingId": incomplete_filing_id,
                "filedForUserId": filed_for_id,
                "reporterNumber": reporter_number,
            },
        )
        return parse_filing_recipients(raw)

    def get_indigency_status(self, payload: dict[str, Any]) -> dict[str, Any]:
        res = self._request_json("POST", "/Case/GetIndigencyStatusForFiler", json_body=payload)
        return res if isinstance(res, dict) else {"indigency": res}

    # --- Connections, Payments & Fees ---

    def get_connections(self) -> list[dict[str, Any]]:
        try:
            return parse_connections(self._request_json("GET", f"/connections?{int(time.time() * 1000)}"))
        except Exception:
            return parse_connections(self._request_json("GET", "/allconnections"))

    def get_payment_accounts(self) -> list[dict[str, Any]]:
        raw = self._request_json("GET", f"/api/payment/getpaymentaccounts?{int(time.time() * 1000)}")
        return parse_payment_accounts(raw)

    def get_payment_transactions(self, *, from_date: str = "", to_date: str = "") -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        if from_date:
            params["fromDate"] = from_date
        if to_date:
            params["toDate"] = to_date
        raw = self._request_json("GET", "/api/payment/transactionsView", params=params or None)
        return parse_transactions(raw)

    def estimate_fees(self, submission_payload: dict[str, Any]) -> dict[str, Any]:
        res = self._request_json("POST", "/filing/fees", json_body=submission_payload)
        return res if isinstance(res, dict) else {"fees": res}

    def validate_bundle(self, submission_payload: dict[str, Any]) -> dict[str, Any]:
        res = self._request_json("POST", "/filing/validatebundle", json_body=submission_payload)
        return res if isinstance(res, dict) else {"validation": res}

    def save_incomplete_filing(self, model_payload: dict[str, Any]) -> dict[str, Any]:
        res = self._request_json("POST", "/filing/incompletefiling", json_body=model_payload)
        return res if isinstance(res, dict) else {"draft": res}

    # --- Stamped Copy Search & Binary Document Downloads ---

    def search_stamped_copies(
        self,
        *,
        case_number: str = "",
        start_date: str = "",
        end_date: str = "",
        include_connections: bool = True,
    ) -> list[dict[str, Any]]:
        if case_number:
            raw = self._request_json(
                "POST",
                "/filing/StampedCopySearchByCaseNumber",
                json_body={"caseNumber": case_number, "includeConnections": bool(include_connections)},
            )
        else:
            s_iso, e_iso = self._date_window(180, start_date, end_date)
            raw = self._request_json(
                "POST",
                "/filing/StampedCopySearch",
                json_body={"startDate": s_iso, "endDate": e_iso, "includeConnections": bool(include_connections)},
            )
        return parse_filing_history(raw)

    def _download_binary(
        self,
        method: str,
        path: str,
        dest_dir: Path,
        fallback_filename: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
    ) -> dict[str, Any]:
        url = self._url(path)
        resp = self._client.request(method, url, params=params, json=json_body)
        if self._is_auth_redirect(resp):
            if self.auto_refresh and self._try_silent_bridge_refresh():
                resp = self._client.request(method, url, params=params, json=json_body)
        if self._is_auth_redirect(resp):
            raise TrueFilingAuthError("TrueFiling session expired while downloading document.")
        if resp.status_code >= 400:
            raise TrueFilingApiError(f"Download {path} failed with HTTP {resp.status_code}")

        content = resp.content
        if not content:
            raise TrueFilingApiError(f"Download {path} returned empty response body.")

        dest_dir.mkdir(parents=True, exist_ok=True)
        fname = _extract_filename_from_cd(resp.headers.get("content-disposition", ""), fallback_filename)
        safe_name = re.sub(r'[<>:"/\\|?*]+', "_", fname).strip() or fallback_filename
        target = dest_dir / safe_name
        target.write_bytes(content)
        sha256 = hashlib.sha256(content).hexdigest()
        self._persist_response_cookies()
        return {
            "local_path": str(target),
            "filename": safe_name,
            "sha256": sha256,
            "size_bytes": len(content),
            "content_type": resp.headers.get("content-type", "application/pdf"),
            "downloaded_at": _now_iso(),
        }

    def download_stamped_copy(
        self,
        filing_id: str,
        dest_dir: Path,
        *,
        court_id: str = "",
        transaction_id: str = "",
        filename: str = "",
    ) -> dict[str, Any]:
        fallback = filename or f"filing_{filing_id}_stamped.pdf"
        if court_id and transaction_id:
            path = (
                f"/court/{urllib.parse.quote(str(court_id))}/filing/{urllib.parse.quote(str(filing_id))}"
                f"/transaction/{urllib.parse.quote(str(transaction_id))}/filestampedcopy"
            )
            try:
                return self._download_binary("GET", path, dest_dir, fallback)
            except TrueFilingApiError:
                pass
        return self._download_binary(
            "GET",
            f"/filing/{urllib.parse.quote(str(filing_id))}/download/stamped",
            dest_dir,
            fallback,
        )

    def download_original_filing(self, filing_id: str, dest_dir: Path, *, filename: str = "") -> dict[str, Any]:
        fallback = filename or f"filing_{filing_id}_original.pdf"
        return self._download_binary(
            "GET",
            f"/filing/{urllib.parse.quote(str(filing_id))}/download",
            dest_dir,
            fallback,
        )

    def download_payment_receipt(
        self,
        court_id: str,
        filing_id: str,
        dest_dir: Path,
        *,
        transaction_id: str = "",
    ) -> dict[str, Any]:
        if transaction_id:
            path = (
                f"/court/{urllib.parse.quote(str(court_id))}/filing/{urllib.parse.quote(str(filing_id))}"
                f"/transaction/{urllib.parse.quote(str(transaction_id))}/paymentreceipt"
            )
        else:
            path = f"/court/{urllib.parse.quote(str(court_id))}/filing/{urllib.parse.quote(str(filing_id))}/paymentReceipt"
        return self._download_binary("GET", path, dest_dir, f"filing_{filing_id}_receipt.pdf")

    def download_rejected_receipt(
        self,
        filing_id: str,
        court_name: str,
        transaction_id: str,
        dest_dir: Path,
    ) -> dict[str, Any]:
        path = (
            f"/filing/{urllib.parse.quote(str(filing_id))}/court/{urllib.parse.quote(str(court_name))}"
            f"/transaction/{urllib.parse.quote(str(transaction_id))}/rejectedreceipt"
        )
        return self._download_binary("GET", path, dest_dir, f"filing_{filing_id}_rejected_receipt.pdf")

    def download_proof_of_service(
        self,
        filing_id: str,
        proof_of_service_id: str,
        dest_dir: Path,
    ) -> dict[str, Any]:
        return self._download_binary(
            "GET",
            f"/filing/{urllib.parse.quote(str(filing_id))}/proofofservice",
            dest_dir,
            f"filing_{filing_id}_proof_of_service.pdf",
            params={"proofOfServiceId": proof_of_service_id},
        )
