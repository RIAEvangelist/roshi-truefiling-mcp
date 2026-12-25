"""Localhost TrueFiling Court-Clerk Sanctuary Studio Dashboard, REST API, PWA & Hosting Server.

Served locally on loopback `127.0.0.1:8799` behind `https://roshi.truefiling.local/` (opt-in Intranet
LAN mode binds `0.0.0.0` with mandatory `rsh_...` Bearer token auth). Includes:
  - Multi-column Studio Layout with draggable resizable splitters (`localStorage` persisted,
    double-click reset), independent Left/Right collapse toggles, Theater Mode (`T`), and
    Immersive Fullscreen Mode (`F`, Fullscreen API + `fullscreenchange` sync)
  - Zen Mokugyo & Mallet animated loader (`/assets/mokugyo.png`, `/assets/mokugyo-mallet.png`)
  - Real PWA manifest (`/manifest.webmanifest`), pass-through Service Worker (`/sw.js`), and
    canonical-origin guarded Local Desktop App Install Modal (`https://roshi.truefiling.local/`)
  - `/setup` Chrome-first clickable visual browser cards (`<fieldset>` radio cards, 0ms sync
    update, browser-accurate inspect URLs, 2s live-attach polling, loopback-only auth endpoints)
  - Filings & Bundles, Returned Bundles, Register of Actions, Cases & Connections, Payments & Fees,
    OCR & Calibrated Decisions Search, Policy & Watch Rules, Hosting, and Multi-AI Connect tabs.
"""

from __future__ import annotations

import json
import mimetypes
import threading
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import CANONICAL_HOSTNAME, CANONICAL_URL, DEFAULT_DASHBOARD_PORT, SERVICE_ID, SERVICE_NAME, __version__
from .auth import AccountStore
from .config import DEFAULT_HOST, DEFAULT_PORT, TRUEFILING_PORTALS
from .converter import download_and_convert_vault_documents, verify_vault_markdown
from .decisions import decisions_search_documents
from .desktop_app import (
    dismiss_app_install_prompt,
    get_app_status,
    install_local_desktop_app,
    open_dashboard_window,
)
from .heartbeat import get_heartbeat_singleton
from .hosting import (
    default_state_dir as hosting_state_dir,
    get_effective_bearer_token,
    get_hosting_info,
    handle_hosting_action,
    is_loopback_request,
    reveal_bearer_token,
    verify_bearer_token,
)
from .live_browser import (
    bring_browser_window_to_front,
    discover_system_browsers,
    open_remote_debugging_setup,
    save_preferred_browser,
)
from .policy import PolicyStore
from .roshi_ecosystem import ecosystem_status, register_async, self_heal_registration_async
from .vault import DocketVault
from .watcher import WatchRuleStore, sync_and_evaluate_watches

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"

_SERVICE_WORKER_JS = """
self.addEventListener('install', (e) => { self.skipWaiting(); });
self.addEventListener('activate', (e) => { e.waitUntil(self.clients.claim()); });
self.addEventListener('fetch', (e) => { /* Pass-through live network strategy */ });
"""


def _build_manifest_json() -> dict[str, Any]:
    return {
        "name": "Roshi's TrueFiling MCP — Court-Clerk Sanctuary",
        "short_name": "Roshi TrueFiling",
        "description": "Multi-portal ImageSoft TrueFiling 3.0 court eFiling, eService, Register of Actions, returned-bundle refiling & SHA-256 conformed-copy vault.",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#08101c",
        "theme_color": "#08101c",
        "icons": [
            {"src": "/assets/logo.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
        ],
    }


DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>Roshi's TrueFiling MCP — Court-Clerk Sanctuary</title>
  <link rel="manifest" href="/manifest.webmanifest" />
  <link rel="icon" type="image/png" href="/assets/logo.png" />
  <meta name="theme-color" content="#08101c" />
  <style>
    :root {
      --bg: #08101c;
      --panel: #0e1829;
      --panel-2: #122036;
      --border: rgba(212,168,83,0.22);
      --gold: #d4a853;
      --cyan: #38bdf8;
      --text: #e8eef7;
      --muted: #94a3b8;
      --danger: #f87171;
      --warn: #fbbf24;
      --ok: #34d399;
      --left-w: 256px;
      --right-w: 330px;
    }
    * { box-sizing: border-box; }
    :focus-visible { outline: 2px solid var(--cyan); outline-offset: 2px; }
    .sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0,0,0,0); white-space: nowrap; border: 0; }
    .skip-link {
      position: fixed; inset-inline-start: 14px; top: -60px; z-index: 9999;
      padding: 8px 14px; border-radius: 9px; font-size: 12px; font-weight: 700;
      background: var(--gold); color: #08101c; text-decoration: none;
    }
    .skip-link:focus, .skip-link:focus-visible { top: 10px; }
    html, body {
      margin: 0; padding: 0; height: 100%; overflow: hidden;
      font-family: 'Segoe UI', system-ui, -apple-system, sans-serif;
      background: radial-gradient(circle at top right, rgba(56,189,248,0.09), transparent 42%), var(--bg);
      color: var(--text);
    }
    .app-shell { display: flex; flex-direction: column; height: 100vh; width: 100%; max-width: 100%; overflow: hidden; }
    header {
      flex: 0 0 auto; display: flex; align-items: center; justify-content: space-between; gap: 12px;
      padding: 10px 16px; background: rgba(14,24,41,0.95); border-bottom: 1px solid var(--border);
      z-index: 20;
    }
    .brand { display: flex; align-items: center; gap: 10px; min-width: 0; }
    .brand img { width: 36px; height: 36px; object-fit: contain; flex-shrink: 0; }
    .brand h1 { margin: 0; font-size: 16px; color: var(--gold); letter-spacing: 0.3px; white-space: nowrap; }
    .brand p { margin: 1px 0 0; font-size: 11px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .hdr-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
    .pill {
      display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px; border-radius: 999px;
      font-size: 11px; font-weight: 700; border: 1px solid var(--border); background: var(--panel-2); color: var(--text);
    }
    .pill.ok { border-color: rgba(52,211,153,0.45); color: var(--ok); }
    .pill.warn { border-color: rgba(251,191,36,0.5); color: var(--warn); }
    .pill.danger { border-color: rgba(248,113,113,0.5); color: var(--danger); }
    button, .btn {
      background: linear-gradient(135deg, rgba(212,168,83,0.20), rgba(56,189,248,0.14));
      color: var(--text); border: 1px solid var(--border); border-radius: 8px;
      padding: 6px 11px; font-size: 12px; font-weight: 600; cursor: pointer; text-decoration: none;
    }
    button:hover, .btn:hover { border-color: var(--gold); }
    button.primary { background: linear-gradient(135deg, #d4a853, #b58932); color: #08101c; border-color: #d4a853; }
    button.active-toggle { border-color: var(--cyan); color: var(--cyan); background: rgba(56,189,248,0.14); }
    .studio-grid {
      flex: 1 1 auto; min-height: 0; display: flex; width: 100%; overflow: hidden;
    }
    aside.rail {
      flex: 0 0 auto; height: 100%; overflow-y: auto; background: rgba(11,20,34,0.92);
      padding: 12px; display: flex; flex-direction: column; gap: 12px;
    }
    #leftRail { width: var(--left-w); border-right: 1px solid var(--border); }
    #rightRail { width: var(--right-w); border-left: 1px solid var(--border); }
    aside.rail.collapsed { display: none; }
    .splitter {
      flex: 0 0 6px; cursor: col-resize; background: transparent; position: relative; z-index: 10;
      transition: background 0.15s;
    }
    .splitter:hover, .splitter.dragging { background: rgba(212,168,83,0.35); }
    .splitter.hidden { display: none; }
    main.workspace {
      flex: 1 1 auto; min-width: 0; height: 100%; overflow-y: auto; padding: 16px 18px 36px;
    }
    .app-shell.theater #leftRail,
    .app-shell.theater #rightRail,
    .app-shell.theater .splitter { display: none !important; }
    .app-shell.immersive header .brand p { display: none; }
    .nav-btn {
      width: 100%; text-align: left; background: transparent; border: 1px solid transparent;
      color: var(--muted); padding: 8px 10px; border-radius: 8px; display: flex; justify-content: space-between; align-items: center;
    }
    .nav-btn:hover { color: var(--text); background: rgba(255,255,255,0.03); }
    .nav-btn.active { background: var(--panel-2); border-color: var(--border); color: var(--gold); }
    .section-title { font-size: 11px; text-transform: uppercase; letter-spacing: 0.7px; color: var(--muted); margin: 4px 0; }
    .stats-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(145px, 1fr)); gap: 10px; margin-bottom: 14px; }
    .stat-card { background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 12px; }
    .stat-card .lbl { font-size: 10px; text-transform: uppercase; letter-spacing: 0.7px; color: var(--muted); }
    .stat-card .val { font-size: 22px; font-weight: 700; margin-top: 4px; color: var(--gold); }
    .stat-card.urgent .val { color: var(--danger); }
    .stat-card.cyan .val { color: var(--cyan); }
    .card { background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 14px; margin-bottom: 14px; }
    .card h2 { margin: 0 0 10px; font-size: 15px; color: var(--gold); display: flex; justify-content: space-between; align-items: center; }
    .row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-bottom: 10px; }
    input, select, textarea {
      background: #091322; color: var(--text); border: 1px solid rgba(148,163,184,0.3);
      border-radius: 8px; padding: 7px 10px; font-size: 12px;
    }
    table { width: 100%; border-collapse: collapse; font-size: 12px; }
    th, td { text-align: left; padding: 8px; border-bottom: 1px solid rgba(148,163,184,0.12); vertical-align: top; }
    th { color: var(--muted); font-size: 10px; text-transform: uppercase; letter-spacing: 0.5px; }
    tr.clickable:hover { background: rgba(56,189,248,0.06); cursor: pointer; }
    .status-badge { display: inline-block; padding: 2px 7px; border-radius: 6px; font-size: 11px; font-weight: 700; }
    .st-ok { background: rgba(52,211,153,0.16); color: var(--ok); }
    .st-urgent { background: rgba(248,113,113,0.18); color: var(--danger); }
    .st-pending { background: rgba(56,189,248,0.16); color: var(--cyan); }
    .clerk-box {
      margin-top: 6px; padding: 7px 9px; border-radius: 8px;
      background: rgba(248,113,113,0.12); border: 1px solid rgba(248,113,113,0.35); color: #fecaca; font-size: 12px;
    }
    .hidden { display: none !important; }
    pre.codebox {
      background: #060d18; border: 1px solid rgba(148,163,184,0.2); border-radius: 8px; padding: 10px;
      font-size: 11px; overflow-x: auto; color: #cbd5e1; margin: 6px 0;
    }
    /* Zen Mokugyo & Mallet Loader */
    .mokugyo-loader {
      display: flex; flex-direction: column; align-items: center; justify-content: center;
      padding: 20px 14px; gap: 8px; text-align: center;
    }
    .mokugyo-stage { position: relative; width: 132px; height: 108px; display: flex; align-items: flex-end; justify-content: center; }
    .mokugyo-body { width: 88px; height: auto; object-fit: contain; transform-origin: center bottom; position: relative; z-index: 2; animation: mokuResonate 1.35s ease-in-out infinite; }
    .mokugyo-mallet { position: absolute; top: 8px; right: -2px; width: 70px; height: auto; object-fit: contain; transform-origin: 85% 65%; z-index: 3; animation: malletTap 1.35s ease-in-out infinite; }
    .mokugyo-ripple { position: absolute; top: 32px; left: 50%; width: 52px; height: 20px; margin-left: -26px; border-radius: 50%; border: 2px solid var(--gold); opacity: 0; pointer-events: none; z-index: 1; animation: mokuRipple 1.35s ease-out infinite; }
    .mokugyo-ripple.r2 { border-color: var(--cyan); animation-delay: 0.14s; }
    @keyframes malletTap { 0%,100% { transform: rotate(22deg); } 44% { transform: rotate(-14deg); } 54% { transform: rotate(10deg); } }
    @keyframes mokuResonate { 0%,40%,100% { transform: scale(1,1); } 46% { transform: scale(1.04,0.96); } 56% { transform: scale(0.99,1.02); } }
    @keyframes mokuRipple { 0%,43% { opacity:0; transform: scale(0.6); } 46% { opacity:0.85; transform: scale(0.9); } 96% { opacity:0; transform: scale(2.1); } 100% { opacity:0; } }
    .modal-backdrop {
      position: fixed; inset: 0; background: rgba(4,8,16,0.72); display: flex; align-items: center;
      justify-content: center; z-index: 100; backdrop-filter: blur(4px);
    }
    .modal-card {
      width: min(460px, 92vw); background: var(--panel); border: 1px solid var(--gold); border-radius: 14px;
      padding: 20px; box-shadow: 0 24px 60px rgba(0,0,0,0.6);
    }
    @media (max-width: 980px) {
      html, body { overflow: auto; }
      .app-shell { height: auto; overflow: visible; }
      header { flex-wrap: wrap; }
      .brand p { white-space: normal; }
      .studio-grid { flex-direction: column; overflow: visible; }
      #leftRail, #rightRail { width: 100% !important; height: auto; border: none; border-bottom: 1px solid var(--border); }
      .splitter { display: none; }
      main.workspace { height: auto; overflow: visible; }
    }
  </style>
</head>
<body>
<a class="skip-link" href="#workspace">Skip to main workspace</a>
<div class="app-shell" id="appShell">
  <header>
    <div class="brand">
      <img src="/assets/logo.png" alt="Roshi TrueFiling Logo" />
      <div>
        <h1>Roshi's TrueFiling MCP</h1>
        <p>Appellate &amp; Trial Court eFiling · Register of Actions · SHA-256 Conformed Vault</p>
      </div>
    </div>
    <div class="hdr-actions">
      <span class="pill ok" id="hostingPill">LOCAL ONLY</span>
      <button id="btnLeftToggle" title="Toggle Navigation Rail">◀ Rail</button>
      <button id="btnRightToggle" title="Toggle Inspector Rail">Inspector ▶</button>
      <button id="btnTheater" title="Theater Mode (Shortcut: T)">Theater (T)</button>
      <button id="btnFullscreen" title="Immersive Fullscreen (Shortcut: F)">Fullscreen (F)</button>
      <button id="btnInstallApp" class="hidden">Install App</button>
      <a class="btn" href="/setup">Account Setup</a>
      <button class="primary" id="btnSyncNow">Sync Docket</button>
    </div>
  </header>

  <div class="studio-grid">
    <aside class="rail" id="leftRail">
      <nav aria-label="Primary Workspace Views">
        <div class="section-title">Workspace Views</div>
        <button class="nav-btn active" data-tab="filings" aria-current="page"><span>Filings &amp; Bundles</span><span class="pill" id="cntFilings">0</span></button>
        <button class="nav-btn" data-tab="returned"><span>Returned Bundles</span><span class="pill danger" id="cntReturned">0</span></button>
        <button class="nav-btn" data-tab="roa"><span>Register of Actions</span><span class="pill" id="cntRoa">0</span></button>
        <button class="nav-btn" data-tab="cases"><span>Cases &amp; Connections</span><span class="pill" id="cntCases">0</span></button>
        <button class="nav-btn" data-tab="ocr"><span>OCR &amp; Decisions Search</span><span class="pill" id="cntPages">0</span></button>
        <button class="nav-btn" data-tab="hosting"><span>Hosting &amp; Policy</span><span class="pill">Safe</span></button>
        <button class="nav-btn" data-tab="connect"><span>Connect AI Hosts</span><span class="pill">MCP</span></button>
      </nav>
      <div>
        <div class="section-title">Configured Accounts</div>
        <div id="accountsList" style="font-size:12px;color:var(--muted);">Loading…</div>
      </div>
      <div>
        <div class="section-title">Supported Portals</div>
        <div style="font-size:11px;color:var(--muted);line-height:1.5;">
          • <strong>tf3.truefiling.com</strong> (CA Appellate &amp; Supreme, GA, OH)<br/>
          • <strong>mifile.courts.michigan.gov</strong> (MiFILE)<br/>
          • Any custom TrueFiling 3.0 URL
        </div>
      </div>
    </aside>

    <div class="splitter" id="leftSplitter" title="Drag to resize · Double-click to reset"></div>

    <main class="workspace" id="workspace" tabindex="-1">
      <div class="stats-grid">
        <div class="stat-card"><div class="lbl">Synced Filings</div><div class="val" id="stFilings">0</div></div>
        <div class="stat-card urgent"><div class="lbl">Returned / Urgent</div><div class="val" id="stUrgent">0</div></div>
        <div class="stat-card cyan"><div class="lbl">Conformed Docs</div><div class="val" id="stDocs">0</div></div>
        <div class="stat-card"><div class="lbl">ROA Entries</div><div class="val" id="stRoa">0</div></div>
        <div class="stat-card"><div class="lbl">Indexed Pages</div><div class="val" id="stPages">0</div></div>
      </div>

      <div id="mokugyoOverlay" class="card hidden">
        <div class="mokugyo-loader">
          <div class="mokugyo-stage">
            <div class="mokugyo-ripple"></div>
            <div class="mokugyo-ripple r2"></div>
            <img class="mokugyo-body" src="/assets/mokugyo.png" alt="Zen Mokugyo" />
            <img class="mokugyo-mallet" src="/assets/mokugyo-mallet.png" alt="Bai Mallet" />
          </div>
          <div id="mokugyoLabel" style="font-size:13px;color:var(--gold);font-weight:600;">Harmonizing TrueFiling docket…</div>
        </div>
      </div>

      <section id="tab-filings" class="tab-panel">
        <div class="card">
          <h2><span>Filings &amp; Bundles</span>
            <div class="row" style="margin:0;">
              <input id="searchBox" placeholder="FTS5 search case, title, clerk note…" />
              <button id="btnSearch">Search</button>
              <button id="btnUrgentOnly">Urgent Only</button>
            </div>
          </h2>
          <div style="overflow-x:auto;">
            <table>
              <thead><tr><th>Filing ID</th><th>Case / Court</th><th>Document</th><th>Status</th><th>Submitted</th></tr></thead>
              <tbody id="filingsBody"><tr><td colspan="5" style="color:var(--muted);">No synced filings yet. Click <strong>Account Setup</strong> then <strong>Sync Docket</strong>.</td></tr></tbody>
            </table>
          </div>
        </div>
      </section>

      <section id="tab-returned" class="tab-panel hidden">
        <div class="card">
          <h2><span>Clerk-Returned Bundles (Correction Queue)</span></h2>
          <div id="returnedList" style="font-size:13px;color:var(--muted);">No returned bundles.</div>
        </div>
      </section>

      <section id="tab-roa" class="tab-panel hidden">
        <div class="card">
          <h2><span>Register of Actions (Court Docket)</span></h2>
          <table>
            <thead><tr><th>Date</th><th>Case</th><th>Type</th><th>Description / Author</th></tr></thead>
            <tbody id="roaBody"><tr><td colspan="4" style="color:var(--muted);">No Register of Actions entries synced yet.</td></tr></tbody>
          </table>
        </div>
      </section>

      <section id="tab-cases" class="tab-panel hidden">
        <div class="card">
          <h2><span>My Cases, Favorite Cases &amp; Delegated Connections</span></h2>
          <div id="casesBox" style="font-size:13px;color:var(--muted);">Loading…</div>
        </div>
      </section>

      <section id="tab-ocr" class="tab-panel hidden">
        <div class="card">
          <h2><span>Local Court PDF OCR &amp; Calibrated Decisions Search</span>
            <button id="btnRunOcr">Run Balanced OCR Batch</button>
          </h2>
          <div class="row">
            <input id="decQuery" style="flex:1;" placeholder="Ask across every converted court PDF page (e.g. fee waiver order, timeliness, stay)..." />
            <button class="primary" id="btnDecSearch">Decisions Search</button>
          </div>
          <div id="decResults" style="font-size:13px;color:var(--muted);">Run OCR on downloaded PDFs, then search locally with zero cloud calls.</div>
        </div>
      </section>

      <section id="tab-hosting" class="tab-panel hidden">
        <div class="card">
          <h2><span>Local-Only &amp; Opt-In Intranet (LAN) Hosting</span></h2>
          <div id="hostingCard" style="font-size:13px;color:var(--muted);">Loading hosting status…</div>
          <div class="row" style="margin-top:10px;">
            <button id="btnToggleIntranet">Toggle Intranet (LAN)</button>
            <button id="btnRotateToken">Rotate Bearer Token</button>
          </div>
        </div>
        <div class="card">
          <h2><span>Filing Safety &amp; Sealed-Case Policy</span></h2>
          <div id="policyCard" style="font-size:13px;color:var(--muted);">Loading policy…</div>
        </div>
      </section>

      <section id="tab-connect" class="tab-panel hidden">
        <div class="card">
          <h2><span>Connect Hermes, OpenClaw, Antigravity, Claude Code, Codex &amp; VS Code</span></h2>
          <p style="font-size:12px;color:var(--muted);">100% local-first MCP (<code>stdio</code>), standalone CLI (<code>roshi-truefiling-cli</code>), and canonical HTTPS API (<code>https://roshi.truefiling.local/api/v1/*</code>).</p>
          <pre class="codebox">{
  "mcpServers": {
    "roshi-truefiling-mcp": {
      "command": "python",
      "args": ["&lt;path-to&gt;/roshi-truefiling-mcp/bootstrap_mcp.py"]
    }
  }
}</pre>
        </div>
      </section>
    </main>

    <div class="splitter" id="rightSplitter" title="Drag to resize · Double-click to reset"></div>

    <aside class="rail" id="rightRail">
      <div class="section-title">Filing Inspector &amp; Clerk Notes</div>
      <div id="inspectorBox" style="font-size:12px;color:var(--muted);line-height:1.5;">
        Select any filing row to inspect its court clerk comments, SHA-256 conformed copies, eService events, and status chain-of-custody.
      </div>
      <div class="section-title" style="margin-top:auto;">Roshi Ecosystem</div>
      <div id="ecoBox" style="font-size:11px;color:var(--muted);line-height:1.5;">Checking sibling MCPs…</div>
    </aside>
  </div>
</div>

<div class="modal-backdrop hidden" id="installModal" role="dialog" aria-modal="true" aria-labelledby="installModalTitle">
  <div class="modal-card">
    <h2 id="installModalTitle" style="margin:0 0 8px;color:var(--gold);font-size:17px;">Install Roshi's TrueFiling as a Local Desktop App</h2>
    <p style="font-size:13px;color:var(--muted);line-height:1.5;">
      Launch <strong>https://roshi.truefiling.local/</strong> in a clean chromeless desktop window with auto-waking Start Menu &amp; Desktop shortcuts.
    </p>
    <div class="row" style="justify-content:flex-end;margin-top:14px;">
      <button id="btnDismissInstall">Not now</button>
      <button class="primary" id="btnConfirmInstall">Install Local App</button>
    </div>
  </div>
</div>

<script>
const CANONICAL_HOST = 'roshi.truefiling.local';
const IS_CANONICAL = window.location.protocol === 'https:' && window.location.hostname.toLowerCase() === CANONICAL_HOST;
let deferredPrompt = null;
let urgentOnly = false;
let preFullscreenState = null;

function esc(s) { return String(s || '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
function showLoader(label) {
  document.getElementById('mokugyoLabel').textContent = label || 'Loading…';
  document.getElementById('mokugyoOverlay').classList.remove('hidden');
}
function hideLoader() { document.getElementById('mokugyoOverlay').classList.add('hidden'); }

// --- Studio Panel Resizers, Collapsible Rails, Theater & Fullscreen ---
const rootStyle = document.documentElement.style;
const leftRail = document.getElementById('leftRail');
const rightRail = document.getElementById('rightRail');
const leftSplitter = document.getElementById('leftSplitter');
const rightSplitter = document.getElementById('rightSplitter');
const shell = document.getElementById('appShell');

function safeGetStorage(k) { try { return window.localStorage.getItem(k); } catch (_) { return null; } }
function safeSetStorage(k, v) { try { window.localStorage.setItem(k, v); } catch (_) {} }
function applySavedLayout() {
  const lw = safeGetStorage('tf_left_w'); if (lw) rootStyle.setProperty('--left-w', lw + 'px');
  const rw = safeGetStorage('tf_right_w'); if (rw) rootStyle.setProperty('--right-w', rw + 'px');
  if (safeGetStorage('tf_left_collapsed') === '1') { leftRail.classList.add('collapsed'); leftSplitter.classList.add('hidden'); }
  if (safeGetStorage('tf_right_collapsed') === '1') { rightRail.classList.add('collapsed'); rightSplitter.classList.add('hidden'); }
}
applySavedLayout();

function wireSplitter(el, side, defW, minW, maxW) {
  let dragging = false;
  el.addEventListener('mousedown', (e) => { dragging = true; el.classList.add('dragging'); e.preventDefault(); });
  el.addEventListener('dblclick', () => {
    rootStyle.setProperty(side === 'left' ? '--left-w' : '--right-w', defW + 'px');
    safeSetStorage(side === 'left' ? 'tf_left_w' : 'tf_right_w', String(defW));
  });
  window.addEventListener('mousemove', (e) => {
    if (!dragging) return;
    let w = side === 'left' ? e.clientX : (window.innerWidth - e.clientX);
    w = Math.max(minW, Math.min(maxW, Math.round(w)));
    rootStyle.setProperty(side === 'left' ? '--left-w' : '--right-w', w + 'px');
    safeSetStorage(side === 'left' ? 'tf_left_w' : 'tf_right_w', String(w));
  });
  window.addEventListener('mouseup', () => { dragging = false; el.classList.remove('dragging'); });
}
wireSplitter(leftSplitter, 'left', 256, 180, 420);
wireSplitter(rightSplitter, 'right', 330, 220, 540);

document.getElementById('btnLeftToggle').onclick = () => {
  shell.classList.remove('theater');
  const c = leftRail.classList.toggle('collapsed');
  leftSplitter.classList.toggle('hidden', c);
  safeSetStorage('tf_left_collapsed', c ? '1' : '0');
};
document.getElementById('btnRightToggle').onclick = () => {
  shell.classList.remove('theater');
  const c = rightRail.classList.toggle('collapsed');
  rightSplitter.classList.toggle('hidden', c);
  safeSetStorage('tf_right_collapsed', c ? '1' : '0');
};
function toggleTheater() {
  const on = shell.classList.toggle('theater');
  document.getElementById('btnTheater').classList.toggle('active-toggle', on);
}
document.getElementById('btnTheater').onclick = toggleTheater;

async function toggleFullscreen() {
  if (!document.fullscreenElement) {
    preFullscreenState = { theater: shell.classList.contains('theater') };
    shell.classList.add('theater', 'immersive');
    try { await document.documentElement.requestFullscreen(); } catch (_) {}
  } else {
    try { await document.exitFullscreen(); } catch (_) {}
  }
}
document.getElementById('btnFullscreen').onclick = toggleFullscreen;
document.addEventListener('fullscreenchange', () => {
  const isFs = Boolean(document.fullscreenElement);
  document.getElementById('btnFullscreen').textContent = isFs ? 'Exit Fullscreen (Esc)' : 'Fullscreen (F)';
  document.getElementById('btnFullscreen').classList.toggle('active-toggle', isFs);
  if (!isFs) {
    shell.classList.remove('immersive');
    if (preFullscreenState && !preFullscreenState.theater) shell.classList.remove('theater');
    preFullscreenState = null;
  }
});
document.addEventListener('keydown', (e) => {
  const tag = (e.target && e.target.tagName || '').toLowerCase();
  if (['input', 'textarea', 'select'].includes(tag) || (e.target && e.target.isContentEditable)) return;
  if (e.key === 't' || e.key === 'T') toggleTheater();
  if (e.key === 'f' || e.key === 'F') toggleFullscreen();
});

// --- Tabs ---
document.querySelectorAll('.nav-btn[data-tab]').forEach(btn => {
  btn.onclick = () => {
    document.querySelectorAll('.nav-btn[data-tab]').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    document.querySelectorAll('.tab-panel').forEach(p => p.classList.add('hidden'));
    document.getElementById('tab-' + btn.dataset.tab).classList.remove('hidden');
  };
});

async function api(path, opts) {
  const res = await fetch(path, opts);
  return await res.json();
}

function statusClass(st) {
  const s = String(st || '').toLowerCase();
  if (['rejected', 'returned', 'failed', 'denied', 'error'].some(k => s.includes(k))) return 'st-urgent';
  if (['accepted', 'filed', 'served', 'completed'].some(k => s.includes(k))) return 'st-ok';
  return 'st-pending';
}

async function inspectFiling(fid) {
  const data = await api('/api/v1/filings/' + encodeURIComponent(fid));
  const f = data.filing;
  if (!f) return;
  let html = `<div style="color:var(--gold);font-weight:700;font-size:14px;">${esc(f.document_title || f.filing_id)}</div>`;
  html += `<div style="margin:4px 0 8px;">Case: <strong>${esc(f.case_number || '—')}</strong> · ${esc(f.court_name || f.portal_code)}</div>`;
  html += `<span class="status-badge ${statusClass(f.status)}">${esc(f.status)}</span>`;
  if (f.clerk_comments) html += `<div class="clerk-box"><strong>Clerk Comment:</strong><br/>${esc(f.clerk_comments)}</div>`;
  const docs = f.documents || [];
  html += `<div class="section-title" style="margin-top:12px;">Vaulted Documents (${docs.length})</div>`;
  docs.forEach(d => {
    html += `<div style="padding:6px 0;border-bottom:1px solid rgba(148,163,184,0.12);"><strong>${esc(d.category)}</strong>: ${esc(d.filename || d.doc_id)}<br/><span style="font-size:10px;color:var(--muted);">SHA-256: ${esc((d.sha256||'').slice(0,16))}…</span></div>`;
  });
  document.getElementById('inspectorBox').innerHTML = html;
}

async function loadState() {
  showLoader('Refreshing TrueFiling vault…');
  try {
    const ov = await api('/api/v1/overview');
    const st = ov.vault_stats || {};
    document.getElementById('stFilings').textContent = st.filings || 0;
    document.getElementById('stUrgent').textContent = st.urgent_or_returned || 0;
    document.getElementById('stDocs').textContent = st.documents || 0;
    document.getElementById('stRoa').textContent = st.register_of_actions || 0;
    document.getElementById('stPages').textContent = st.indexed_pages || 0;
    document.getElementById('cntFilings').textContent = st.filings || 0;
    document.getElementById('cntReturned').textContent = st.returned_bundles || 0;
    document.getElementById('cntRoa').textContent = st.register_of_actions || 0;
    document.getElementById('cntCases').textContent = st.favorite_cases || 0;
    document.getElementById('cntPages').textContent = st.indexed_pages || 0;

    const accts = ov.accounts || [];
    document.getElementById('accountsList').innerHTML = accts.length
      ? accts.map(a => `<div style="padding:6px 0;border-bottom:1px solid rgba(148,163,184,0.12);"><strong style="color:var(--text);">${esc(a.alias)}</strong> <span class="pill">${esc(a.portal_code)}</span><br/><span>${esc(a.email || a.full_name || 'Connected')}</span></div>`).join('')
      : 'No accounts connected yet. Open <strong>Account Setup</strong>.';

    const h = ov.hosting || {};
    const hPill = document.getElementById('hostingPill');
    const isLan = h.mode === 'intranet';
    hPill.textContent = isLan ? 'INTRANET (LAN)' : 'LOCAL ONLY';
    hPill.className = 'pill ' + (isLan ? 'warn' : 'ok');
    document.getElementById('hostingCard').innerHTML =
      `Mode: <strong>${esc(h.mode || 'local_only')}</strong> · Canonical URL: <strong>${esc(h.canonical_url || 'https://roshi.truefiling.local/')}</strong><br/>` +
      `Auth Token: <code>${esc(h.token_preview || 'auto-generated on LAN')}</code>`;

    const pol = ov.policy || {};
    document.getElementById('policyCard').innerHTML =
      `Locked: <strong>${pol.locked ? 'YES (CLI-locked)' : 'No'}</strong> · Draft-Only Mode: <strong>${pol.draft_only_mode ? 'ON' : 'OFF'}</strong> · Max Bundle Fee Cap: <strong>$${pol.max_bundle_fee_usd || 500}</strong>`;

    const eco = ov.ecosystem || {};
    document.getElementById('ecoBox').innerHTML =
      `Server Manager: ${eco.server_manager?.online ? '🟢 Online' : '⚪ Offline'}<br/>` +
      `Model Manager: ${eco.model_manager?.online ? '🟢 Online' : '⚪ Offline'}<br/>` +
      `Agent Board: ${eco.agent_board?.online ? '🟢 Online' : '⚪ Offline'}<br/>` +
      `Speech MCP: ${eco.speech_daemon?.online ? '🟢 Online' : '⚪ Offline'}`;

    const q = encodeURIComponent(document.getElementById('searchBox').value || '');
    const fRes = await api(`/api/v1/filings?q=${q}&urgent=${urgentOnly ? '1' : '0'}`);
    const rows = fRes.filings || [];
    document.getElementById('filingsBody').innerHTML = rows.length
      ? rows.map(f => `<tr class="clickable" onclick="inspectFiling('${esc(f.filing_id)}')"><td><code>${esc(f.filing_id)}</code></td><td><strong>${esc(f.case_number || '—')}</strong><br/><span style="color:var(--muted);">${esc(f.court_name || f.portal_code)}</span></td><td>${esc(f.document_title || f.document_type || '—')}${f.clerk_comments ? `<div class="clerk-box">${esc(f.clerk_comments)}</div>` : ''}</td><td><span class="status-badge ${statusClass(f.status)}">${esc(f.status)}</span></td><td>${esc((f.submitted_at || '').slice(0,16))}</td></tr>`).join('')
      : '<tr><td colspan="5" style="color:var(--muted);">No matching filings in local vault yet.</td></tr>';

    const rRes = await api('/api/v1/returned');
    const rbs = rRes.returned_bundles || [];
    document.getElementById('returnedList').innerHTML = rbs.length
      ? rbs.map(r => `<div class="clerk-box"><strong>${esc(r.case_number || r.returned_bundle_id)}</strong> (${esc(r.court_name)})<br/>${esc(r.clerk_comments || 'Returned for correction')}</div>`).join('')
      : 'No returned bundles pending correction.';

    const roaRes = await api('/api/v1/roa');
    const roas = roaRes.entries || [];
    document.getElementById('roaBody').innerHTML = roas.length
      ? roas.map(e => `<tr><td>${esc((e.action_date||'').slice(0,16))}</td><td>${esc(e.case_number)}</td><td>${esc(e.action_type)}</td><td>${esc(e.description)}<br/><span style="color:var(--muted);">${esc(e.author)}</span></td></tr>`).join('')
      : '<tr><td colspan="4" style="color:var(--muted);">No Register of Actions entries synced yet.</td></tr>';

    const cRes = await api('/api/v1/cases');
    document.getElementById('casesBox').innerHTML =
      `<strong>Favorite Cases (${(cRes.cases||[]).length}):</strong> ` +
      ((cRes.cases||[]).map(c => esc(c.case_number || c.case_title)).join(', ') || 'None') +
      `<br/><br/><strong>Connections (${(cRes.connections||[]).length}):</strong> ` +
      ((cRes.connections||[]).map(c => `${esc(c.full_name)} (${esc(c.email)})`).join(', ') || 'None');
  } finally {
    hideLoader();
  }
}

document.getElementById('btnSearch').onclick = loadState;
document.getElementById('btnUrgentOnly').onclick = () => {
  urgentOnly = !urgentOnly;
  document.getElementById('btnUrgentOnly').classList.toggle('active-toggle', urgentOnly);
  loadState();
};
document.getElementById('btnSyncNow').onclick = async () => {
  showLoader('Syncing TrueFiling filings, returned bundles & stamped copies…');
  try { await api('/api/v1/sync', { method: 'POST' }); await loadState(); } finally { hideLoader(); }
};
document.getElementById('btnRunOcr').onclick = async () => {
  showLoader('Running resource-safe Balanced PDF-to-Markdown OCR…');
  try {
    const res = await api('/api/v1/ocr/run', { method: 'POST' });
    document.getElementById('decResults').innerHTML = `<pre class="codebox">${esc(JSON.stringify(res, null, 2))}</pre>`;
    await loadState();
  } finally { hideLoader(); }
};
document.getElementById('btnDecSearch').onclick = async () => {
  const q = document.getElementById('decQuery').value.trim();
  if (!q) return;
  showLoader('Searching converted court filings locally…');
  try {
    const res = await api('/api/v1/decisions/search?q=' + encodeURIComponent(q));
    const hits = res.matches || [];
    document.getElementById('decResults').innerHTML = hits.length
      ? hits.map(h => `<div class="card" style="margin:8px 0;"><strong>Case ${esc(h.case_number)} · Page ${h.page_number}</strong> <span class="pill">${esc(h.decision_backend)}</span><p style="font-size:12px;margin:6px 0;">${esc(h.evidence_quote || h.snippet)}</p></div>`).join('')
      : 'No matching pages found.';
  } finally { hideLoader(); }
};
document.getElementById('btnToggleIntranet').onclick = async () => {
  const cur = await api('/api/v1/hosting');
  const act = cur.mode === 'intranet' ? 'disable_intranet' : 'enable_intranet';
  await api('/api/v1/hosting', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ action: act }) });
  await loadState();
};
document.getElementById('btnRotateToken').onclick = async () => {
  await api('/api/v1/hosting', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ action: 'rotate_token' }) });
  await loadState();
};

// --- PWA Registration & Canonical-Origin Guarded Install Modal ---
if ('serviceWorker' in navigator && IS_CANONICAL) {
  navigator.serviceWorker.register('/sw.js').catch(() => {});
  window.addEventListener('beforeinstallprompt', (e) => {
    e.preventDefault();
    deferredPrompt = e;
    document.getElementById('btnInstallApp').classList.remove('hidden');
  });
  (async () => {
    try {
      const st = await api('/api/v1/app/status');
      if (!st.installed && !st.dismissed) {
        document.getElementById('btnInstallApp').classList.remove('hidden');
        document.getElementById('installModal').classList.remove('hidden');
      }
    } catch (_) {}
  })();
}
document.getElementById('btnInstallApp').onclick = () => document.getElementById('installModal').classList.remove('hidden');
document.getElementById('btnDismissInstall').onclick = async () => {
  document.getElementById('installModal').classList.add('hidden');
  await api('/api/v1/app/dismiss-install', { method: 'POST' });
};
document.getElementById('btnConfirmInstall').onclick = async () => {
  if (deferredPrompt) { try { deferredPrompt.prompt(); await deferredPrompt.userChoice; } catch (_) {} }
  await api('/api/v1/app/install', { method: 'POST' });
  document.getElementById('installModal').classList.add('hidden');
  document.getElementById('btnInstallApp').classList.add('hidden');
};

function syncDashboardDocumentLocale() {
  try {
    const raw = (Array.isArray(navigator.languages) && navigator.languages[0]) || navigator.language || 'en';
    const base = (typeof Intl !== 'undefined' && Intl.Locale) ? new Intl.Locale(raw).language : String(raw).split('-')[0];
    const clean = (base || 'en').toLowerCase();
    document.documentElement.lang = clean;
    document.documentElement.dir = clean === 'ar' || clean === 'he' ? 'rtl' : 'ltr';
  } catch (_) {}
}
syncDashboardDocumentLocale();
loadState();
</script>
</body>
</html>
"""

SETUP_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>TrueFiling Account Access Setup — Roshi's TrueFiling MCP</title>
  <link rel="icon" type="image/png" href="/assets/logo.png" />
  <style>
    :root { --bg:#08101c; --panel:#0e1829; --panel-2:#122036; --gold:#d4a853; --cyan:#38bdf8; --text:#e8eef7; --muted:#94a3b8; --ok:#34d399; }
    * { box-sizing:border-box; }
    :focus-visible { outline: 2px solid var(--cyan); outline-offset: 2px; }
    .skip-link {
      position: fixed; inset-inline-start: 14px; top: -60px; z-index: 9999;
      padding: 8px 14px; border-radius: 9px; font-size: 12px; font-weight: 700;
      background: var(--gold); color: #08101c; text-decoration: none;
    }
    .skip-link:focus, .skip-link:focus-visible { top: 10px; }
    body { margin:0; font-family:'Segoe UI',system-ui,sans-serif; background:var(--bg); color:var(--text); padding:24px; }
    @media (max-width: 640px) { body { padding: 14px; } .grid2 { grid-template-columns: 1fr; } }
    .wrap { max-width:860px; margin:0 auto; }
    .card { background:var(--panel); border:1px solid rgba(212,168,83,0.25); border-radius:14px; padding:20px; margin-bottom:16px; }
    h1 { margin:0 0 6px; color:var(--gold); font-size:20px; }
    fieldset.browser-grid { border:none; padding:0; margin:12px 0; display:grid; grid-template-columns:repeat(auto-fit, minmax(175px, 1fr)); gap:10px; }
    label.bcard {
      display:flex; flex-direction:column; gap:6px; padding:12px; border-radius:10px; cursor:pointer;
      background:var(--panel-2); border:2px solid rgba(148,163,184,0.22); transition:border-color 0.12s;
    }
    label.bcard.active { border-color:var(--gold); box-shadow:0 0 0 1px rgba(212,168,83,0.4); }
    label.bcard input { display:none; }
    .badge { display:inline-block; font-size:10px; font-weight:700; padding:2px 7px; border-radius:999px; background:rgba(52,211,153,0.16); color:var(--ok); width:fit-content; }
    .badge.gold { background:rgba(212,168,83,0.2); color:var(--gold); }
    input, select { background:#091322; color:var(--text); border:1px solid rgba(148,163,184,0.3); border-radius:8px; padding:8px 10px; font-size:13px; width:100%; }
    .grid2 { display:grid; grid-template-columns:1fr 1fr; gap:10px; margin:10px 0; }
    button { background:linear-gradient(135deg, rgba(212,168,83,0.22), rgba(56,189,248,0.16)); color:var(--text); border:1px solid rgba(212,168,83,0.35); border-radius:8px; padding:9px 14px; font-weight:600; cursor:pointer; }
    button.primary { background:linear-gradient(135deg, #d4a853, #b58932); color:#08101c; border-color:#d4a853; }
    .hint { font-size:12px; color:var(--muted); margin:8px 0; line-height:1.5; }
  </style>
</head>
<body>
<a class="skip-link" href="#main-content">Skip to account setup</a>
<main class="wrap" id="main-content" tabindex="-1">
  <div class="card">
    <div style="display:flex;align-items:center;gap:12px;margin-bottom:10px;">
      <img src="/assets/logo.png" width="44" height="44" alt="" />
      <div>
        <h1>TrueFiling Account Access Setup</h1>
        <div class="hint" style="margin:0;">Connect privately on your machine — supports TWiN's Bridge, live Google Chrome / Edge profiles, and Cloudflare Turnstile.</div>
      </div>
    </div>

    <strong style="font-size:12px;color:var(--gold);">1. Choose Your Browser (Live Profile Recommended)</strong>
    <fieldset class="browser-grid" id="browserCards"></fieldset>
    <div id="browserCallout" class="hint" role="status" aria-live="polite">Detecting installed browsers…</div>

    <div class="grid2">
      <div><label for="inpAlias" style="font-size:11px;color:var(--muted);">Account Alias</label><input id="inpAlias" value="default" /></div>
      <div><label for="inpPortal" style="font-size:11px;color:var(--muted);">TrueFiling Portal</label>
        <select id="inpPortal">
          <option value="truefiling">TrueFiling 3.0 (CA Appellate/Supreme, GA, OH — tf3.truefiling.com)</option>
          <option value="california">California Courts of Appeal &amp; Supreme Court (tf3.truefiling.com)</option>
          <option value="michigan">MiFILE — Michigan Courts (mifile.courts.michigan.gov)</option>
          <option value="georgia">Georgia Probate Courts (tf3.truefiling.com)</option>
          <option value="ohio">Ohio Courts (tf3.truefiling.com)</option>
        </select>
      </div>
    </div>

    <div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:12px;">
      <button class="primary" id="btnConnectLive">Connect via Live Google Chrome</button>
      <button id="btnOpenInspect" style="display:none;">Open chrome://inspect/#remote-debugging</button>
      <button id="btnConnectDedicated">Use Dedicated Isolated Profile</button>
      <a href="/" style="margin-left:auto;color:var(--cyan);align-self:center;font-size:13px;">← Back to Sanctuary Studio</a>
    </div>
    <pre id="setupOut" role="status" aria-live="polite" style="background:#060d18;padding:10px;border-radius:8px;font-size:11px;margin-top:12px;display:none;"></pre>
  </div>
</main>
<script>
let browsersData = null;
let selectedId = 'chrome';

function renderBrowsers() {
  if (!browsersData) return;
  const list = browsersData.browsers || [];
  const box = document.getElementById('browserCards');
  box.innerHTML = list.map(b => {
    const active = b.id === selectedId;
    return `<label class="bcard ${active ? 'active' : ''}" data-id="${b.id}">
      <input type="radio" name="browser" value="${b.id}" ${active ? 'checked' : ''} />
      <strong>${b.name}</strong>
      <div style="display:flex;gap:4px;flex-wrap:wrap;">
        ${active ? '<span class="badge gold">✓ Active</span>' : ''}
        ${b.live_attach_ready ? '<span class="badge">Live Profile Ready</span>' : ''}
      </div>
    </label>`;
  }).join('');
  box.querySelectorAll('label.bcard').forEach(card => {
    card.onclick = () => {
      selectedId = card.dataset.id;
      syncSelectionUI();
      fetch('/api/v1/auth/browser', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({ browser: selectedId }) }).catch(()=>{});
    };
  });
  syncSelectionUI();
}

function syncSelectionUI() {
  const b = (browsersData?.browsers || []).find(x => x.id === selectedId) || { name: 'Google Chrome', remote_debugging_url: 'chrome://inspect/#remote-debugging', live_attach_ready: false };
  document.querySelectorAll('label.bcard').forEach(el => el.classList.toggle('active', el.dataset.id === selectedId));
  document.getElementById('btnConnectLive').textContent = 'Connect via Live ' + b.name;
  const inspectBtn = document.getElementById('btnOpenInspect');
  inspectBtn.textContent = 'Open ' + (b.remote_debugging_url || 'chrome://inspect/#remote-debugging') + ' in ' + b.name;
  inspectBtn.style.display = b.live_attach_ready ? 'none' : 'inline-block';
  document.getElementById('browserCallout').textContent = b.live_attach_ready
    ? `Live ${b.name} profile is ready — we will reuse your signed-in TrueFiling session with zero password typing.`
    : `If TWiN's Bridge isn't connected yet, enable remote debugging in ${b.name} (${b.remote_debugging_url}) or use your real Chrome window.`;
}

async function pollBrowsers() {
  try {
    const d = await (await fetch('/api/v1/auth/browsers')).json();
    browsersData = d;
    if (!selectedId || !(d.browsers||[]).some(b => b.id === selectedId)) selectedId = d.effective_browser || 'chrome';
    renderBrowsers();
  } catch (_) {}
}
pollBrowsers();
setInterval(pollBrowsers, 2000);

document.getElementById('btnOpenInspect').onclick = async () => {
  await fetch('/api/v1/auth/open-remote-debugging', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({ browser: selectedId, force_open: true }) });
};
async function doConnect(mode) {
  const out = document.getElementById('setupOut');
  out.style.display = 'block';
  out.textContent = 'Connecting to TrueFiling… complete sign-in / Cloudflare Turnstile in the browser window if prompted.';
  const res = await (await fetch('/api/v1/auth/connect', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({
      account: document.getElementById('inpAlias').value.trim() || 'default',
      portal: document.getElementById('inpPortal').value,
      browser_id: selectedId,
      mode,
    }),
  })).json();
  out.textContent = JSON.stringify(res, null, 2);
}
document.getElementById('btnConnectLive').onclick = () => doConnect('live');
document.getElementById('btnConnectDedicated').onclick = () => doConnect('dedicated');
function syncSetupDocumentLocale() {
  try {
    const raw = (Array.isArray(navigator.languages) && navigator.languages[0]) || navigator.language || 'en';
    const base = (typeof Intl !== 'undefined' && Intl.Locale) ? new Intl.Locale(raw).language : String(raw).split('-')[0];
    const clean = (base || 'en').toLowerCase();
    document.documentElement.lang = clean;
    document.documentElement.dir = clean === 'ar' || clean === 'he' ? 'rtl' : 'ltr';
  } catch (_) {}
}
syncSetupDocumentLocale();
</script>
</body>
</html>
"""


class TrueFilingDashboardServer:
    """Thread-safe localhost Court-Clerk Sanctuary Studio & REST API server."""

    def __init__(self, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> None:
        self.host = host
        self.port = int(port)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def is_running(self) -> bool:
        return self._server is not None and self._thread is not None and self._thread.is_alive()

    def _effective_bind_host(self) -> str:
        info = get_hosting_info(state_dir=hosting_state_dir())
        return "0.0.0.0" if info.get("mode") == "intranet" else "127.0.0.1"

    def start(self) -> dict[str, Any]:
        with self._lock:
            if self.is_running:
                return self.status()
            bind_host = self._effective_bind_host()
            handler_cls = self._make_handler()
            from .hosting import LOCAL_HOSTNAME as _LAN_CANON_HOST, load_hosting_config
            from .lan_share import wrap_handler_with_lan_share

            def _lan_state(_h: Any) -> dict[str, Any]:
                sdir = hosting_state_dir()
                hc = load_hosting_config(sdir)
                tok = str(get_effective_bearer_token(state_dir=sdir) or hc.get("bearer_token") or "").strip()
                return {
                    "intranet_enabled": str(hc.get("mode") or "local_only") == "intranet" or bind_host in ("0.0.0.0", "::"),
                    "require_auth": bool(hc.get("require_auth", True)),
                    "bearer_token": tok,
                    "port": int(self.port),
                }

            handler_cls = wrap_handler_with_lan_share(
                handler_cls,
                service_name="Roshi's TrueFiling",
                local_hostname=_LAN_CANON_HOST,
                get_state_fn=_lan_state,
            )
            from .lan_share import bind_http_server_with_fallback

            srv, actual_port, _fell_back = bind_http_server_with_fallback(
                ThreadingHTTPServer, bind_host, self.port, handler_cls
            )
            self.port = actual_port
            srv.daemon_threads = True
            self._server = srv
            self._thread = threading.Thread(target=srv.serve_forever, name="roshi-truefiling-dashboard", daemon=True)
            self._thread.start()
            register_async(port=self.port, bind_host=bind_host, expected_exposure="intranet" if bind_host == "0.0.0.0" else "local_only")
            self_heal_registration_async(self.port)
            return self.status()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            if self._server is not None:
                try:
                    self._server.shutdown()
                    self._server.server_close()
                except Exception:
                    pass
                self._server = None
            self._thread = None
            return self.status()

    def restart(self) -> dict[str, Any]:
        self.stop()
        return self.start()

    def status(self) -> dict[str, Any]:
        return {
            "running": self.is_running,
            "service": SERVICE_ID,
            "name": SERVICE_NAME,
            "version": __version__,
            "canonical_hostname": CANONICAL_HOSTNAME,
            "url": f"{CANONICAL_URL}/",
            "port": self.port,
            "hosting": get_hosting_info(state_dir=hosting_state_dir()),
        }

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        dashboard_ref = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def _send_bytes(self, code: int, body: bytes, content_type: str, extra_headers: dict[str, str] | None = None) -> None:
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                if extra_headers:
                    for k, v in extra_headers.items():
                        self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _send_json(self, code: int, obj: Any) -> None:
                self._send_bytes(code, json.dumps(obj, default=str).encode("utf-8"), "application/json; charset=utf-8")

            def _read_json(self) -> dict[str, Any]:
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    if n <= 0:
                        return {}
                    raw = self.rfile.read(min(n, 2_000_000))
                    obj = json.loads(raw.decode("utf-8"))
                    return obj if isinstance(obj, dict) else {}
                except Exception:
                    return {}

            def _is_loopback(self) -> bool:
                return is_loopback_request(self.client_address[0] if self.client_address else None, self.headers)

            def _check_access(self, *, loopback_only: bool = False) -> bool:
                if self._is_loopback():
                    return True
                if loopback_only:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "Loopback access required."})
                    return False
                info = get_hosting_info(state_dir=hosting_state_dir())
                if info.get("mode") != "intranet":
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "Service is in local_only mode."})
                    return False
                if info.get("require_auth", True):
                    expected = get_effective_bearer_token(state_dir=hosting_state_dir())
                    if not verify_bearer_token(self.headers.get("Authorization", ""), expected):
                        self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Valid Bearer token required for Intranet access."})
                        return False
                return True

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                qs = urllib.parse.parse_qs(parsed.query)

                if path == "/api/v1/health":
                    self._send_json(200, {"status": "ok", "service": SERVICE_ID, "version": __version__, "canonical_url": f"{CANONICAL_URL}/"})
                    return
                if not self._check_access():
                    return
                if path in ("/", "/index.html"):
                    self._send_bytes(200, DASHBOARD_HTML.encode("utf-8"), "text/html; charset=utf-8")
                    return
                if path == "/setup":
                    self._send_bytes(200, SETUP_HTML.encode("utf-8"), "text/html; charset=utf-8")
                    return
                if path == "/manifest.webmanifest":
                    self._send_bytes(200, json.dumps(_build_manifest_json()).encode("utf-8"), "application/manifest+json")
                    return
                if path == "/sw.js":
                    self._send_bytes(200, _SERVICE_WORKER_JS.encode("utf-8"), "application/javascript")
                    return
                if path.startswith("/assets/"):
                    fname = Path(path[len("/assets/"):]).name
                    fp = ASSETS_DIR / fname
                    if fp.is_file():
                        ctype = mimetypes.guess_type(str(fp))[0] or "application/octet-stream"
                        self._send_bytes(200, fp.read_bytes(), ctype)
                        return
                    self._send_json(404, {"error": "Asset not found"})
                    return
                if path == "/api/v1/overview":
                    store = AccountStore()
                    vault = DocketVault()
                    pol = PolicyStore(store.config_dir).load()
                    self._send_json(
                        200,
                        {
                            "service": SERVICE_ID,
                            "version": __version__,
                            "canonical_url": f"{CANONICAL_URL}/",
                            "accounts": [a.safe_dict() for a in store.list_accounts()],
                            "portals": [p.to_dict() for p in TRUEFILING_PORTALS.values()],
                            "vault_stats": vault.stats(),
                            "policy": pol.to_dict(),
                            "hosting": get_hosting_info(state_dir=hosting_state_dir()),
                            "heartbeat": get_heartbeat_singleton().status(),
                            "ecosystem": ecosystem_status(),
                        },
                    )
                    return
                if path == "/api/v1/filings":
                    vault = DocketVault()
                    q = (qs.get("q", [""])[0] or "").strip()
                    urg = (qs.get("urgent", ["0"])[0] or "0") == "1"
                    rows = vault.search_docket(q, limit=100) if q else vault.list_filings(urgent_only=urg, limit=100)
                    self._send_json(200, {"count": len(rows), "filings": rows})
                    return
                if path.startswith("/api/v1/filings/"):
                    fid = urllib.parse.unquote(path[len("/api/v1/filings/"):])
                    vault = DocketVault()
                    self._send_json(200, {"filing": vault.get_filing(fid)})
                    return
                if path == "/api/v1/returned":
                    vault = DocketVault()
                    self._send_json(200, {"returned_bundles": vault.list_returned_bundles()})
                    return
                if path == "/api/v1/roa":
                    vault = DocketVault()
                    self._send_json(200, {"entries": vault.list_register_of_actions()})
                    return
                if path == "/api/v1/cases":
                    vault = DocketVault()
                    self._send_json(200, {"cases": vault.list_favorite_cases(), "connections": vault.list_connections()})
                    return
                if path == "/api/v1/decisions/search":
                    q = (qs.get("q", [""])[0] or "").strip()
                    vault = DocketVault()
                    self._send_json(200, decisions_search_documents(vault, q))
                    return
                if path == "/api/v1/hosting":
                    self._send_json(200, get_hosting_info(state_dir=hosting_state_dir()))
                    return
                if path == "/api/v1/hosting/token":
                    if not self._check_access(loopback_only=True):
                        return
                    self._send_json(200, reveal_bearer_token(state_dir=hosting_state_dir()))
                    return
                if path == "/api/v1/app/status":
                    self._send_json(200, get_app_status())
                    return
                if path == "/api/v1/auth/browsers":
                    self._send_json(200, discover_system_browsers(config_dir=AccountStore().config_dir))
                    return
                self._send_json(404, {"error": f"Unknown route: {path}"})

            def do_POST(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                body = self._read_json()

                if path in (
                    "/api/v1/auth/browser",
                    "/api/v1/auth/open-remote-debugging",
                    "/api/v1/auth/focus-browser",
                    "/api/v1/auth/connect",
                    "/api/v1/app/open",
                    "/api/v1/app/install",
                    "/api/v1/app/dismiss-install",
                ):
                    if not self._check_access(loopback_only=True):
                        return
                elif not self._check_access():
                    return

                if path == "/api/v1/auth/browser":
                    saved = save_preferred_browser(str(body.get("browser") or "chrome"), config_dir=AccountStore().config_dir)
                    self._send_json(200, {"saved": True, "preferred_browser": saved})
                    return
                if path == "/api/v1/auth/open-remote-debugging":
                    res = open_remote_debugging_setup(
                        str(body.get("browser") or "chrome"),
                        force_open=bool(body.get("force_open", True)),
                    )
                    self._send_json(200, res)
                    return
                if path == "/api/v1/auth/focus-browser":
                    ok = bring_browser_window_to_front(str(body.get("browser") or "chrome"))
                    self._send_json(200, {"focused": ok})
                    return
                if path == "/api/v1/auth/connect":
                    store = AccountStore()
                    res = store.login_via_browser(
                        str(body.get("account") or "default"),
                        portal=str(body.get("portal") or ""),
                        browser_id=str(body.get("browser_id") or ""),
                        mode=str(body.get("mode") or "live"),
                    )
                    self._send_json(200, res)
                    return
                if path == "/api/v1/sync":
                    store = AccountStore()
                    vault = DocketVault()
                    res = sync_and_evaluate_watches(
                        store=store,
                        vault=vault,
                        policy_store=PolicyStore(store.config_dir),
                        rule_store=WatchRuleStore(store.config_dir),
                        account=str(body.get("account") or ""),
                    )
                    self._send_json(200, res)
                    return
                if path == "/api/v1/ocr/run":
                    vault = DocketVault()
                    res = download_and_convert_vault_documents(
                        vault,
                        case_number=str(body.get("case_number") or ""),
                        resource_profile=str(body.get("resource_profile") or "balanced"),
                    )
                    self._send_json(200, res)
                    return
                if path == "/api/v1/ocr/verify":
                    self._send_json(200, verify_vault_markdown(DocketVault()))
                    return
                if path == "/api/v1/hosting":
                    act = str(body.get("action") or "status")
                    res = handle_hosting_action(act, state_dir=hosting_state_dir(), require_auth=bool(body.get("require_auth", True)))
                    if act in ("enable_intranet", "disable_intranet", "rotate_token"):
                        threading.Thread(target=dashboard_ref.restart, daemon=True).start()
                    self._send_json(200, res)
                    return
                if path == "/api/v1/app/open":
                    self._send_json(200, open_dashboard_window())
                    return
                if path == "/api/v1/app/install":
                    self._send_json(200, install_local_desktop_app())
                    return
                if path == "/api/v1/app/dismiss-install":
                    self._send_json(200, dismiss_app_install_prompt())
                    return
                self._send_json(404, {"error": f"Unknown route: {path}"})

        return Handler


_DASHBOARD_LOCK = threading.Lock()
_DASHBOARD_SINGLETON: TrueFilingDashboardServer | None = None


def get_dashboard_singleton(host: str = DEFAULT_HOST, port: int = DEFAULT_DASHBOARD_PORT) -> TrueFilingDashboardServer:
    global _DASHBOARD_SINGLETON
    with _DASHBOARD_LOCK:
        if _DASHBOARD_SINGLETON is None:
            _DASHBOARD_SINGLETON = TrueFilingDashboardServer(host=host, port=port)
        return _DASHBOARD_SINGLETON
