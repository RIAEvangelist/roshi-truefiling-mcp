"""Configuration, unified OS-native TWiN/Roshi storage paths, and multi-portal TrueFiling 3.0 presets.

Storage Standard (`TWiN/Roshi-MCP`):
  - Windows: `%LOCALAPPDATA%\\TWiN\\Roshi-MCP\\truefiling\\` (state/, vault/, exports/, logs/)
  - macOS:   `~/Library/Application Support/TWiN/Roshi-MCP/truefiling/`
  - Linux:   `${XDG_DATA_HOME:-~/.local/share}/TWiN/Roshi-MCP/truefiling/`
  - Shared:  `<root>/shared/` (`auth_preferences.json`, `caption_skip_patterns.txt`, `privacy_patterns.json`)
  - Overridable via `TWIN_ROSHI_HOME` or `ROSHI_TRUEFILING_HOME` (and per-dir overrides).
"""

from __future__ import annotations

import os
import sys
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import CANONICAL_HOSTNAME, DEFAULT_DASHBOARD_PORT


def get_twin_roshi_root() -> Path:
    """Return the unified OS-native TWiN/Roshi-MCP shared storage root."""
    override = os.environ.get("TWIN_ROSHI_HOME", "").strip()
    if override:
        return Path(os.path.expanduser(override)).resolve()
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return (Path(local_app) / "TWiN" / "Roshi-MCP").resolve()
    if sys.platform == "darwin":
        return (Path.home() / "Library" / "Application Support" / "TWiN" / "Roshi-MCP").resolve()
    xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return (Path(xdg) / "TWiN" / "Roshi-MCP").resolve()


def get_shared_dir() -> Path:
    """Return `<TWiN/Roshi-MCP>/shared/` for cross-MCP user configs and patterns."""
    return get_twin_roshi_root() / "shared"


def get_service_root() -> Path:
    """Return the isolated TrueFiling service root under `<TWiN/Roshi-MCP>/truefiling/`."""
    override = os.environ.get("ROSHI_TRUEFILING_HOME", "").strip()
    if override:
        return Path(os.path.expanduser(override)).resolve()
    return get_twin_roshi_root() / "truefiling"


@dataclass(frozen=True)
class TrueFilingPortalPreset:
    code: str
    name: str
    jurisdiction: str
    origin: str
    notes: str = ""

    @property
    def base_url(self) -> str:
        return self.origin.rstrip("/")

    @property
    def login_url(self) -> str:
        return f"{self.base_url}/login"

    @property
    def dashboard_url(self) -> str:
        return f"{self.base_url}/"

    @property
    def available_courts_url(self) -> str:
        return f"{self.base_url}/availablecourts"

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "name": self.name,
            "jurisdiction": self.jurisdiction,
            "origin": self.origin,
            "base_url": self.base_url,
            "login_url": self.login_url,
            "dashboard_url": self.dashboard_url,
            "available_courts_url": self.available_courts_url,
            "notes": self.notes,
        }


# Verified ImageSoft TrueFiling 3.0 (`ng-app="Imagesoft"`) portal deployments
TRUEFILING_PORTALS: dict[str, TrueFilingPortalPreset] = {
    "truefiling": TrueFilingPortalPreset(
        code="truefiling",
        name="TrueFiling 3.0 (CA Appellate & Supreme, GA, OH, LA, NV & National Courts)",
        jurisdiction="US-MULTI",
        origin="https://tf3.truefiling.com",
        notes=(
            "Primary ImageSoft TrueFiling 3.0 portal powering the Supreme Court of California, "
            "all 6 California Courts of Appeal Districts, Georgia Probate Courts, Ohio courts, and more."
        ),
    ),
    "california": TrueFilingPortalPreset(
        code="california",
        name="California Appellate Courts & Supreme Court (TrueFiling 3.0)",
        jurisdiction="CA",
        origin="https://tf3.truefiling.com",
        notes="California Supreme Court and 1st–6th District Courts of Appeal via tf3.truefiling.com.",
    ),
    "michigan": TrueFilingPortalPreset(
        code="michigan",
        name="MiFILE — Michigan Statewide Courts (TrueFiling 3.0)",
        jurisdiction="MI",
        origin="https://mifile.courts.michigan.gov",
        notes="Michigan Trial Courts, Court of Appeals, and Court of Claims running TrueFiling 3.0.",
    ),
    "georgia": TrueFilingPortalPreset(
        code="georgia",
        name="Georgia Probate & Local Courts (TrueFiling 3.0)",
        jurisdiction="GA",
        origin="https://tf3.truefiling.com",
        notes="Georgia county Probate Courts hosted on the TrueFiling 3.0 gateway.",
    ),
    "ohio": TrueFilingPortalPreset(
        code="ohio",
        name="Ohio Participating Courts & Commissions (TrueFiling 3.0)",
        jurisdiction="OH",
        origin="https://tf3.truefiling.com",
        notes="Participating Ohio municipal courts and appellate commissions on TrueFiling 3.0.",
    ),
}

_PORTAL_ALIASES: dict[str, str] = {
    "tf3": "truefiling",
    "default": "truefiling",
    "national": "truefiling",
    "ca": "california",
    "ca_appellate": "california",
    "ca_appeals": "california",
    "mi": "michigan",
    "mifile": "michigan",
    "ga": "georgia",
    "oh": "ohio",
}

DEFAULT_PORTAL_CODE = (
    os.environ.get("TRUEFILING_DEFAULT_PORTAL", "truefiling").strip().lower() or "truefiling"
)


def resolve_portal(portal: str = "", custom_url: str = "") -> TrueFilingPortalPreset:
    """Resolve a preset code, alias, or custom TrueFiling 3.0 URL into a TrueFilingPortalPreset."""
    raw_custom = (custom_url or "").strip()
    raw_portal = (portal or "").strip()

    if raw_portal.startswith(("http://", "https://")) and not raw_custom:
        raw_custom = raw_portal
        raw_portal = ""

    if raw_custom:
        parsed = urllib.parse.urlparse(raw_custom)
        if not parsed.scheme or not parsed.netloc:
            raise ValueError(f"Invalid custom TrueFiling portal URL: {raw_custom!r}")
        origin = f"{parsed.scheme}://{parsed.netloc}"
        slug = (parsed.hostname or "custom").split(".")[0].lower()
        return TrueFilingPortalPreset(
            code=raw_portal.lower() or slug,
            name=f"Custom TrueFiling Portal ({parsed.netloc})",
            jurisdiction="CUSTOM",
            origin=origin,
            notes="Custom user-supplied TrueFiling 3.0 portal URL.",
        )

    key = (raw_portal or DEFAULT_PORTAL_CODE).strip().lower().replace("-", "_").replace(" ", "_")
    key = _PORTAL_ALIASES.get(key, key)
    if key in TRUEFILING_PORTALS:
        return TRUEFILING_PORTALS[key]
    raise ValueError(
        f"Unknown TrueFiling portal {portal!r}. Use a preset ({', '.join(sorted(TRUEFILING_PORTALS))}) "
        "or pass a full portal URL like 'https://tf3.truefiling.com' or 'https://mifile.courts.michigan.gov'."
    )


_SERVICE_ROOT = get_service_root()

DEFAULT_CONFIG_DIR = Path(
    os.environ.get("TRUEFILING_MCP_CONFIG_DIR") or (_SERVICE_ROOT / "state")
)
DEFAULT_VAULT_DIR = Path(
    os.environ.get("TRUEFILING_MCP_VAULT_DIR") or (_SERVICE_ROOT / "vault")
)
DEFAULT_EXPORTS_DIR = Path(
    os.environ.get("TRUEFILING_MCP_EXPORTS_DIR") or (_SERVICE_ROOT / "exports")
)
DEFAULT_LOGS_DIR = Path(
    os.environ.get("TRUEFILING_MCP_LOGS_DIR") or (_SERVICE_ROOT / "logs")
)

DEFAULT_PORT = int(os.environ.get("TRUEFILING_MCP_PORT") or DEFAULT_DASHBOARD_PORT)
DEFAULT_HOST = os.environ.get("TRUEFILING_MCP_HOST") or "127.0.0.1"
LOCAL_HOSTNAME = CANONICAL_HOSTNAME

# Default TrueFiling upload guardrails (individual courts may set tighter limits via /getCourtPolicy/{courtId})
DEFAULT_MAX_DOCUMENT_BYTES = 26_214_400  # 25 MB
DEFAULT_MAX_BUNDLE_BYTES = 52_428_800  # 50 MB
ALLOWED_UPLOAD_EXTENSIONS = frozenset({".pdf", ".doc", ".docx", ".rtf", ".tif", ".tiff", ".txt", ".odt"})

FILING_TYPES = (
    "eFile Only",
    "eFile and eServe",
    "eServe Only",
    "Case Initiation",
)

# Verified TrueFiling 3.0 filing & bundle lifecycle statuses
FILING_STATUSES = (
    "Draft",
    "Unsubmitted",
    "Pending",
    "Submitted",
    "In Review",
    "Under Review",
    "Accepted",
    "Filed",
    "Served",
    "Completed",
    "Rejected",
    "Returned",
    "Returned for Correction",
    "Failed",
    "Cancelled",
)

URGENT_STATUSES = frozenset(
    {
        "Rejected",
        "Returned",
        "Returned for Correction",
        "Returned To Filer",
        "Submission Failed",
        "Failed",
        "Denied",
        "Error",
        "Payment Failed",
    }
)

COMPLETED_STATUSES = frozenset(
    {
        "Accepted",
        "Filed",
        "Served",
        "Completed",
        "Processed",
        "Manually Accepted",
        "Approved",
    }
)


def ensure_private_dir(path: Path) -> Path:
    """Create a directory and tighten permissions on POSIX systems."""
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path


def tighten_file_permissions(path: Path) -> None:
    """Restrict secret file permissions to owner read/write on POSIX."""
    if os.name != "nt" and path.exists():
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
