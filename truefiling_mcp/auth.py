"""Multi-account, multi-portal TrueFiling 3.0 credential vault, live-browser CDP / TWiN's Bridge session manager.

SECURITY CONTRACT:
- Never log, return, or print raw passwords or session cookies in tool outputs.
- Credentials and session cookies are encrypted at rest via `crypto.py` (Windows DPAPI on Windows,
  PBKDF2-HMAC-SHA256 + owner-only 0600 keyfile on POSIX) under `<TWiN/Roshi-MCP>/truefiling/state/accounts/<slug>/`.
- Never bypass Cloudflare Turnstile or CAPTCHA gates; when interactive verification is needed,
  attach to the user's real Chrome profile (via TWiN's Bridge or live CDP) or present the visible
  browser window so the user can sign in directly.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import (
    DEFAULT_CONFIG_DIR,
    DEFAULT_PORTAL_CODE,
    ensure_private_dir,
    resolve_portal,
    tighten_file_permissions,
)
from .crypto import read_encrypted_file, write_encrypted_file


def slugify_account(name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", (name or "").strip().lower()).strip("_.")
    return slug or "default"


def detect_system_browser_channel() -> tuple[str | None, str | None]:
    """Detect installed Chrome or Edge so Playwright doesn't require a large Chromium download."""
    candidates: list[tuple[str, list[str]]] = [
        (
            "chrome",
            [
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                str(Path.home() / r"AppData\Local\Google\Chrome\Application\chrome.exe"),
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/usr/bin/google-chrome",
                "/usr/bin/google-chrome-stable",
            ],
        ),
        (
            "msedge",
            [
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                "/usr/bin/microsoft-edge",
            ],
        ),
    ]
    for channel, paths in candidates:
        for p in paths:
            if Path(p).exists():
                return channel, p
    for cmd, channel in (("google-chrome", "chrome"), ("chrome", "chrome"), ("msedge", "msedge")):
        found = shutil.which(cmd)
        if found:
            return channel, found
    return None, None


def parse_cookie_header_string(
    cookie_header: str,
    domain: str = "tf3.truefiling.com",
) -> list[dict[str, Any]]:
    """Parse an HTTP `Cookie: a=b; c=d` header into Playwright/httpx cookie dicts."""
    out: list[dict[str, Any]] = []
    for chunk in cookie_header.split(";"):
        chunk = chunk.strip()
        if "=" not in chunk:
            continue
        name, val = chunk.split("=", 1)
        name = name.strip()
        val = val.strip()
        if not name:
            continue
        out.append(
            {
                "name": name,
                "value": val,
                "domain": domain,
                "path": "/",
                "secure": True,
                "httpOnly": False,
            }
        )
    return out


def is_truefiling_portal_reachable(portal_base_url: str, timeout: float = 5.0) -> dict[str, Any]:
    """Quick connectivity check to `<portal_base_url>/login`."""
    url = f"{portal_base_url.rstrip('/')}/login"
    t0 = time.monotonic()
    req = urllib.request.Request(url, headers={"User-Agent": "RoshiTrueFilingMCP/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(4096).decode("utf-8", errors="replace")
            return {
                "reachable": True,
                "status_code": resp.status,
                "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                "is_truefiling_v3": ("TrueFilingConfig" in raw or 'ng-app="Imagesoft"' in raw),
                "turnstile_present": "challenges.cloudflare.com/turnstile" in raw,
                "url": url,
            }
    except Exception as exc:
        return {
            "reachable": False,
            "error": str(exc),
            "latency_ms": round((time.monotonic() - t0) * 1000, 1),
            "url": url,
        }


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def ensure_dashboard_daemon_running(
    port: int | None = None,
    *,
    wait_seconds: float = 4.0,
) -> dict[str, Any]:
    """Ensure the localhost TrueFiling dashboard daemon is listening on `127.0.0.1:<port>`."""
    import subprocess
    import sys

    from . import CANONICAL_URL, DEFAULT_DASHBOARD_PORT

    eff_port = int(port or DEFAULT_DASHBOARD_PORT)
    health_url = f"http://127.0.0.1:{eff_port}/api/v1/health"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _is_up() -> bool:
        try:
            with opener.open(health_url, timeout=0.6) as resp:
                return 200 <= resp.status < 300
        except Exception:
            return False

    if _is_up():
        return {"running": True, "already_running": True, "port": eff_port, "url": f"{CANONICAL_URL}/"}

    kwargs: dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    else:
        kwargs["start_new_session"] = True

    try:
        subprocess.Popen([sys.executable, "-m", "truefiling_mcp.cli", "dashboard", "--port", str(eff_port)], **kwargs)
    except Exception as exc:
        return {"running": False, "port": eff_port, "error": str(exc)}

    deadline = time.monotonic() + max(0.5, float(wait_seconds))
    while time.monotonic() < deadline:
        if _is_up():
            return {"running": True, "already_running": False, "port": eff_port, "url": f"{CANONICAL_URL}/"}
        time.sleep(0.2)
    return {"running": False, "port": eff_port, "url": f"{CANONICAL_URL}/"}


@dataclass
class AccountProfile:
    alias: str
    portal_code: str = DEFAULT_PORTAL_CODE
    portal_name: str = ""
    portal_origin: str = ""
    portal_base_url: str = ""
    email: str = ""
    user_id: str = ""
    full_name: str = ""
    bar_number: str = ""
    organization_id: str = ""
    organization_name: str = ""
    is_attorney: bool = False
    roles: list[str] = field(default_factory=list)
    has_stored_credentials: bool = False
    has_cookies: bool = False
    crypto_scheme: str = ""
    last_login_at: str = ""
    last_verified_at: str = ""
    created_at: str = field(default_factory=_now_iso)

    def ensure_portal_defaults(self) -> None:
        preset = resolve_portal(self.portal_code or DEFAULT_PORTAL_CODE, self.portal_base_url)
        self.portal_code = preset.code
        if not self.portal_name:
            self.portal_name = preset.name
        if not self.portal_origin:
            self.portal_origin = preset.origin
        if not self.portal_base_url:
            self.portal_base_url = preset.base_url

    @property
    def login_url(self) -> str:
        self.ensure_portal_defaults()
        return f"{self.portal_base_url.rstrip('/')}/login"

    @property
    def dashboard_url(self) -> str:
        self.ensure_portal_defaults()
        return f"{self.portal_base_url.rstrip('/')}/"

    @property
    def portal_host(self) -> str:
        self.ensure_portal_defaults()
        return (urllib.parse.urlparse(self.portal_origin).hostname or "tf3.truefiling.com").lower()

    def safe_dict(self) -> dict[str, Any]:
        """Return strictly secret-free account metadata safe for MCP tools, logs, and dashboards."""
        self.ensure_portal_defaults()
        return {
            "alias": self.alias,
            "portal_code": self.portal_code,
            "portal_name": self.portal_name,
            "portal_origin": self.portal_origin,
            "portal_base_url": self.portal_base_url,
            "email": self.email,
            "user_id": self.user_id,
            "full_name": self.full_name,
            "bar_number": self.bar_number,
            "organization_id": self.organization_id,
            "organization_name": self.organization_name,
            "is_attorney": self.is_attorney,
            "roles": list(self.roles),
            "has_stored_credentials": self.has_stored_credentials,
            "has_cookies": self.has_cookies,
            "crypto_scheme": self.crypto_scheme,
            "last_login_at": self.last_login_at,
            "last_verified_at": self.last_verified_at,
            "created_at": self.created_at,
        }


class AccountStore:
    """Manages encrypted multi-account, multi-portal TrueFiling credentials, cookies & browser profiles."""

    def __init__(self, config_dir: Path | None = None) -> None:
        self.config_dir = Path(config_dir or DEFAULT_CONFIG_DIR)
        self.accounts_dir = self.config_dir / "accounts"
        self.default_file = self.config_dir / "default_account.txt"

    def account_dir(self, alias: str) -> Path:
        return self.accounts_dir / slugify_account(alias)

    def profile_path(self, alias: str) -> Path:
        return self.account_dir(alias) / "profile.json"

    def credentials_path(self, alias: str) -> Path:
        return self.account_dir(alias) / "credentials.enc"

    def cookies_path(self, alias: str) -> Path:
        return self.account_dir(alias) / "cookies.enc"

    def browser_profile_dir(self, alias: str) -> Path:
        return self.account_dir(alias) / "browser_profile"

    def list_accounts(self) -> list[AccountProfile]:
        if not self.accounts_dir.exists():
            return []
        out: list[AccountProfile] = []
        for child in sorted(self.accounts_dir.iterdir()):
            if not child.is_dir():
                continue
            prof_file = child / "profile.json"
            if prof_file.is_file():
                try:
                    raw = json.loads(prof_file.read_text(encoding="utf-8"))
                    prof = AccountProfile(
                        alias=str(raw.get("alias") or child.name),
                        portal_code=str(raw.get("portal_code") or DEFAULT_PORTAL_CODE),
                        portal_name=str(raw.get("portal_name") or ""),
                        portal_origin=str(raw.get("portal_origin") or ""),
                        portal_base_url=str(raw.get("portal_base_url") or ""),
                        email=str(raw.get("email") or ""),
                        user_id=str(raw.get("user_id") or ""),
                        full_name=str(raw.get("full_name") or ""),
                        bar_number=str(raw.get("bar_number") or ""),
                        organization_id=str(raw.get("organization_id") or ""),
                        organization_name=str(raw.get("organization_name") or ""),
                        is_attorney=bool(raw.get("is_attorney", False)),
                        roles=list(raw.get("roles") or []),
                        has_stored_credentials=(child / "credentials.enc").exists(),
                        has_cookies=(child / "cookies.enc").exists(),
                        crypto_scheme=str(raw.get("crypto_scheme") or ""),
                        last_login_at=str(raw.get("last_login_at") or ""),
                        last_verified_at=str(raw.get("last_verified_at") or ""),
                        created_at=str(raw.get("created_at") or _now_iso()),
                    )
                    prof.ensure_portal_defaults()
                    out.append(prof)
                except Exception:
                    continue
        return out

    def get_default_alias(self) -> str:
        if self.default_file.is_file():
            val = self.default_file.read_text(encoding="utf-8").strip()
            if val:
                return slugify_account(val)
        accts = self.list_accounts()
        return accts[0].alias if accts else "default"

    def set_default_alias(self, alias: str) -> str:
        slug = slugify_account(alias)
        ensure_private_dir(self.config_dir)
        self.default_file.write_text(slug + "\n", encoding="utf-8")
        tighten_file_permissions(self.default_file)
        return slug

    def get_account(self, alias: str | None = None) -> AccountProfile:
        slug = slugify_account(alias or self.get_default_alias())
        p = self.profile_path(slug)
        if not p.is_file():
            raise KeyError(
                f"TrueFiling account '{slug}' is not configured yet. "
                "Call `connect_account(...)` or `open_account_setup(...)` first."
            )
        raw = json.loads(p.read_text(encoding="utf-8"))
        prof = AccountProfile(
            alias=slug,
            portal_code=str(raw.get("portal_code") or DEFAULT_PORTAL_CODE),
            portal_name=str(raw.get("portal_name") or ""),
            portal_origin=str(raw.get("portal_origin") or ""),
            portal_base_url=str(raw.get("portal_base_url") or ""),
            email=str(raw.get("email") or ""),
            user_id=str(raw.get("user_id") or ""),
            full_name=str(raw.get("full_name") or ""),
            bar_number=str(raw.get("bar_number") or ""),
            organization_id=str(raw.get("organization_id") or ""),
            organization_name=str(raw.get("organization_name") or ""),
            is_attorney=bool(raw.get("is_attorney", False)),
            roles=list(raw.get("roles") or []),
            has_stored_credentials=self.credentials_path(slug).exists(),
            has_cookies=self.cookies_path(slug).exists(),
            crypto_scheme=str(raw.get("crypto_scheme") or ""),
            last_login_at=str(raw.get("last_login_at") or ""),
            last_verified_at=str(raw.get("last_verified_at") or ""),
            created_at=str(raw.get("created_at") or _now_iso()),
        )
        prof.ensure_portal_defaults()
        return prof

    def get_or_create_account(
        self,
        alias: str = "default",
        *,
        portal: str = "",
        portal_url: str = "",
    ) -> AccountProfile:
        slug = slugify_account(alias)
        try:
            prof = self.get_account(slug)
            if portal or portal_url:
                preset = resolve_portal(portal or prof.portal_code, portal_url)
                prof.portal_code = preset.code
                prof.portal_name = preset.name
                prof.portal_origin = preset.origin
                prof.portal_base_url = preset.base_url
                self.save_account(prof)
            return prof
        except KeyError:
            preset = resolve_portal(portal or DEFAULT_PORTAL_CODE, portal_url)
            prof = AccountProfile(
                alias=slug,
                portal_code=preset.code,
                portal_name=preset.name,
                portal_origin=preset.origin,
                portal_base_url=preset.base_url,
            )
            self.save_account(prof)
            if not self.default_file.exists():
                self.set_default_alias(slug)
            return prof

    def save_account(self, profile: AccountProfile) -> AccountProfile:
        profile.alias = slugify_account(profile.alias)
        profile.ensure_portal_defaults()
        adir = ensure_private_dir(self.account_dir(profile.alias))
        profile.has_stored_credentials = self.credentials_path(profile.alias).exists()
        profile.has_cookies = self.cookies_path(profile.alias).exists()
        p = adir / "profile.json"
        p.write_text(json.dumps(profile.safe_dict(), indent=2) + "\n", encoding="utf-8")
        tighten_file_permissions(p)
        return profile

    def remove_account(self, alias: str) -> bool:
        slug = slugify_account(alias)
        adir = self.account_dir(slug)
        if not adir.exists():
            return False
        shutil.rmtree(adir, ignore_errors=True)
        if self.default_file.is_file() and self.default_file.read_text(encoding="utf-8").strip() == slug:
            remaining = self.list_accounts()
            if remaining:
                self.set_default_alias(remaining[0].alias)
            else:
                self.default_file.unlink(missing_ok=True)
        return True

    def save_credentials(
        self,
        alias: str,
        email: str,
        password: str,
        *,
        portal: str = "",
        portal_url: str = "",
    ) -> AccountProfile:
        prof = self.get_or_create_account(alias, portal=portal, portal_url=portal_url)
        ensure_private_dir(self.account_dir(prof.alias))
        scheme = write_encrypted_file(
            self.credentials_path(prof.alias),
            {"email": email.strip(), "password": password, "saved_at": _now_iso()},
            config_dir=self.config_dir,
        )
        prof.email = email.strip()
        prof.has_stored_credentials = True
        prof.crypto_scheme = scheme
        return self.save_account(prof)

    def load_credentials(self, alias: str) -> dict[str, str] | None:
        p = self.credentials_path(slugify_account(alias))
        if not p.is_file():
            return None
        try:
            data = read_encrypted_file(p, config_dir=self.config_dir)
            if isinstance(data, dict) and data.get("email") and data.get("password"):
                return {"email": str(data["email"]), "password": str(data["password"])}
        except Exception:
            return None
        return None

    def save_session_bundle(
        self,
        alias: str,
        *,
        cookies: list[dict[str, Any]] | None = None,
        anti_forgery_token: str | None = None,
    ) -> AccountProfile:
        prof = self.get_or_create_account(alias)
        existing = self.load_session_bundle(prof.alias)
        merged = {
            "cookies": cookies if cookies is not None else existing.get("cookies", []),
            "anti_forgery_token": (
                anti_forgery_token
                if anti_forgery_token is not None
                else existing.get("anti_forgery_token", "")
            ),
            "saved_at": _now_iso(),
        }
        scheme = write_encrypted_file(
            self.cookies_path(prof.alias),
            merged,
            config_dir=self.config_dir,
        )
        prof.has_cookies = bool(merged["cookies"])
        prof.crypto_scheme = scheme
        prof.last_login_at = _now_iso()
        return self.save_account(prof)

    def load_session_bundle(self, alias: str) -> dict[str, Any]:
        p = self.cookies_path(slugify_account(alias))
        if not p.is_file():
            return {"cookies": [], "anti_forgery_token": ""}
        try:
            data = read_encrypted_file(p, config_dir=self.config_dir)
            if isinstance(data, dict):
                return {
                    "cookies": list(data.get("cookies") or []),
                    "anti_forgery_token": str(data.get("anti_forgery_token") or ""),
                    "saved_at": str(data.get("saved_at") or ""),
                }
        except Exception:
            pass
        return {"cookies": [], "anti_forgery_token": ""}

    def import_cookie_header(
        self,
        alias: str,
        cookie_header: str,
        *,
        portal: str = "",
        portal_url: str = "",
    ) -> AccountProfile:
        prof = self.get_or_create_account(alias, portal=portal, portal_url=portal_url)
        cookies = parse_cookie_header_string(cookie_header, domain=prof.portal_host)
        if not cookies:
            raise ValueError("No valid `name=value` cookies found in cookie_header.")
        return self.save_session_bundle(prof.alias, cookies=cookies)

    def _capture_cookies_via_twin_bridge(
        self,
        prof: AccountProfile,
        *,
        browser_id: str = "",
        timeout_seconds: int = 180,
    ) -> dict[str, Any] | None:
        """Fast silent cookie capture (or guided interactive sign-in) via TWiN's Bridge when available."""
        try:
            from .twin_bridge_client import (
                TwinBridgeClient,
                TwinBridgeInstalledButUnavailableError,
                ensure_twin_bridge_session,
            )
        except Exception:
            return None

        sess = ensure_twin_bridge_session(
            prof.dashboard_url,
            browser_id=browser_id or None,
            account_hint=prof.email or prof.alias,
            mcp_id="roshi-truefiling-mcp",
            wake_if_closed=True,
            raise_if_installed=True,
        )
        if not sess:
            return None

        client = TwinBridgeClient(
            mcp_id="roshi-truefiling-mcp",
            session_id=str(sess.get("session_id") or ""),
            browser_id=str(sess.get("browser") or browser_id or ""),
            profile_directory=str(sess.get("profile_directory") or ""),
            account_hint=prof.email or prof.alias,
        )

        # First try silent domain-scoped cookie pull (zero visible tabs if user is already signed in!)
        host = prof.portal_host
        root_dom = ".".join(host.split(".")[-2:]) if "." in host else host
        try:
            cookies = client.get_cookies(domains=[host, root_dom], urls=[prof.dashboard_url])
            if cookies:
                self.save_session_bundle(prof.alias, cookies=cookies)
                from .client import TrueFilingClient

                with TrueFilingClient(store=self, alias=prof.alias, auto_refresh=False) as api:
                    ver = api.verify_session()
                if ver.get("authenticated"):
                    return {
                        "authenticated": True,
                        "method": "twin_bridge_silent_cookies",
                        "verified": ver,
                        "account": self.get_account(prof.alias).safe_dict(),
                    }
        except Exception:
            pass

        # Otherwise open/reuse a real tab in the user's browser with the Under Agent Control indicator
        try:
            ctx, page, _opened = client.open_context_and_page(
                prof.login_url,
                match_prefixes=[prof.portal_origin],
                activate=True,
                service_name="Roshi TrueFiling",
                status_text="Waiting for sign-in…",
            )
            deadline = time.monotonic() + max(15, int(timeout_seconds))
            while time.monotonic() < deadline:
                cur_url = (page.url or "").lower()
                if "/login" not in cur_url and prof.portal_host in cur_url:
                    cookies = ctx.cookies([prof.dashboard_url])
                    if cookies:
                        self.save_session_bundle(prof.alias, cookies=cookies)
                        from .client import TrueFilingClient

                        with TrueFilingClient(store=self, alias=prof.alias, auto_refresh=False) as api:
                            ver = api.verify_session()
                        if ver.get("authenticated"):
                            page.set_indicator("Connected", mode="watching", service_name="Roshi TrueFiling")
                            return {
                                "authenticated": True,
                                "method": "twin_bridge_interactive",
                                "verified": ver,
                                "account": self.get_account(prof.alias).safe_dict(),
                            }
                time.sleep(1.5)
            page.clear_indicator()
        except TwinBridgeInstalledButUnavailableError:
            raise
        except Exception:
            return None
        return {"authenticated": False, "method": "twin_bridge_timeout", "error": "Timed out waiting for TrueFiling login."}

    def login_via_browser(
        self,
        alias: str = "default",
        *,
        portal: str = "",
        portal_url: str = "",
        browser_id: str = "",
        mode: str = "live",
        headless: bool = False,
        use_stored_credentials: bool = False,
        timeout_seconds: int = 240,
    ) -> dict[str, Any]:
        """Connect a TrueFiling account using TWiN's Bridge, live Chrome CDP, or a zero-flag dedicated profile.

        Never bypasses Cloudflare Turnstile or CAPTCHA — lets the user sign in interactively in their
        real browser window whenever Turnstile or interactive login is required.
        """
        prof = self.get_or_create_account(alias, portal=portal, portal_url=portal_url)
        mode_l = (mode or "live").strip().lower()

        if mode_l == "live" and not headless:
            tb_res = self._capture_cookies_via_twin_bridge(
                prof,
                browser_id=browser_id,
                timeout_seconds=timeout_seconds,
            )
            if tb_res and tb_res.get("authenticated"):
                return tb_res

        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            return {
                "authenticated": False,
                "error": f"Playwright is not installed ({exc}). Install with `pip install playwright`.",
            }

        from .live_browser import (
            bring_browser_window_to_front,
            detect_live_browser_cdp,
            discover_system_browsers,
            open_remote_debugging_setup,
        )

        # Live browser CDP path (auto-spawns Chrome onto the real TrueFiling URL if closed)
        if mode_l == "live" and not headless:
            discovered = discover_system_browsers(config_dir=self.config_dir)
            chosen_id = (browser_id or discovered.get("effective_browser") or "chrome").strip().lower()
            cdp_info = detect_live_browser_cdp(chosen_id)
            if not cdp_info:
                from .browser_profiles import open_browser_profile_url

                open_browser_profile_url(
                    prof.dashboard_url,
                    browser_id=chosen_id,
                    account_hint=prof.email or prof.alias,
                    mcp_id="roshi-truefiling-mcp",
                )
                wait_until = time.monotonic() + 8.0
                while time.monotonic() < wait_until:
                    cdp_info = detect_live_browser_cdp(chosen_id)
                    if cdp_info:
                        break
                    time.sleep(0.4)
            if not cdp_info:
                setup_res = open_remote_debugging_setup(chosen_id, force_open=True)
                return {
                    "authenticated": False,
                    "status": "needs_remote_debugging_toggle",
                    "browser": chosen_id,
                    "account": prof.alias,
                    "remote_debugging": setup_res,
                    "message": (
                        f"Needs {chosen_id} remote debugging enabled. Opened inspect page; "
                        "enable remote debugging and retry `connect_account`."
                    ),
                }

            bring_browser_window_to_front(chosen_id)
            with sync_playwright() as pw:
                try:
                    browser = pw.chromium.connect_over_cdp(cdp_info["ws_url"], timeout=60_000)
                except Exception as exc:
                    err_s = str(exc)
                    if "403" in err_s or "Forbidden" in err_s or "WebSocket" in err_s:
                        setup_res = open_remote_debugging_setup(chosen_id, force_open=True)
                        return {
                            "authenticated": False,
                            "status": "cdp_rejected_403",
                            "browser": chosen_id,
                            "remote_debugging": setup_res,
                            "error": err_s,
                        }
                    raise
                try:
                    ctx = browser.contexts[0] if browser.contexts else browser.new_context()
                    page = None
                    for p in ctx.pages:
                        if prof.portal_host in (p.url or "").lower():
                            page = p
                            break
                    if page is None:
                        page = ctx.new_page()
                        page.goto(prof.dashboard_url, wait_until="domcontentloaded", timeout=35_000)
                    page.bring_to_front()
                    deadline = time.monotonic() + max(20, int(timeout_seconds))
                    while time.monotonic() < deadline:
                        cur = (page.url or "").lower()
                        if prof.portal_host in cur and "/login" not in cur:
                            cookies = ctx.cookies([prof.dashboard_url])
                            if cookies:
                                self.save_session_bundle(prof.alias, cookies=cookies)
                                from .client import TrueFilingClient

                                with TrueFilingClient(store=self, alias=prof.alias, auto_refresh=False) as api:
                                    ver = api.verify_session()
                                if ver.get("authenticated"):
                                    return {
                                        "authenticated": True,
                                        "method": "live_cdp",
                                        "browser": chosen_id,
                                        "verified": ver,
                                        "account": self.get_account(prof.alias).safe_dict(),
                                    }
                        time.sleep(1.2)
                    return {
                        "authenticated": False,
                        "method": "live_cdp",
                        "error": "Timed out waiting for TrueFiling login to complete.",
                    }
                finally:
                    try:
                        browser.close()
                    except Exception:
                        pass

        # Dedicated zero-flag Playwright persistent profile fallback
        channel, browser_exe = detect_system_browser_channel()
        profile_dir = ensure_private_dir(self.browser_profile_dir(prof.alias))
        launch_kwargs: dict[str, Any] = {
            "user_data_dir": str(profile_dir),
            "headless": bool(headless),
            "ignore_default_args": ["--enable-automation", "--no-sandbox"],
        }
        if channel:
            launch_kwargs["channel"] = channel
        elif browser_exe and Path(browser_exe).is_file():
            launch_kwargs["executable_path"] = browser_exe

        creds = self.load_credentials(prof.alias) if use_stored_credentials else None
        with sync_playwright() as pw:
            ctx = pw.chromium.launch_persistent_context(**launch_kwargs)
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.goto(prof.login_url, wait_until="domcontentloaded", timeout=35_000)

                # Fill stored credentials only if requested; NEVER bypass Cloudflare Turnstile
                if creds and "/login" in (page.url or "").lower():
                    try:
                        page.locator("#Email").fill(creds["email"])
                        page.locator("#Password, input[type='password']").first.fill(creds["password"])
                    except Exception:
                        pass

                deadline = time.monotonic() + max(20, int(timeout_seconds))
                while time.monotonic() < deadline:
                    cur = (page.url or "").lower()
                    if prof.portal_host in cur and "/login" not in cur:
                        cookies = ctx.cookies([prof.dashboard_url])
                        if cookies:
                            self.save_session_bundle(prof.alias, cookies=cookies)
                            from .client import TrueFilingClient

                            with TrueFilingClient(store=self, alias=prof.alias, auto_refresh=False) as api:
                                ver = api.verify_session()
                            if ver.get("authenticated"):
                                return {
                                    "authenticated": True,
                                    "method": "dedicated_browser",
                                    "verified": ver,
                                    "account": self.get_account(prof.alias).safe_dict(),
                                }
                    time.sleep(1.2)
                return {
                    "authenticated": False,
                    "method": "dedicated_browser",
                    "error": "Timed out waiting for TrueFiling login (complete Cloudflare Turnstile / sign-in in the browser window).",
                }
            finally:
                try:
                    ctx.close()
                except Exception:
                    pass
