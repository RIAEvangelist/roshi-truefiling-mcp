"""100% Local, Cross-Platform Auditable Court-Filing PDF -> Markdown Converter for TrueFiling.

Key capabilities:
  1. Resource-safe bulk execution (`resource_profile`: `gentle` | `balanced` | `max`) enforcing
     OS CPU affinity, lower process priority, ONNXRuntime thread/spin caps, and RAM headroom gates.
  2. High-DPI court page rendering (`_rendered_pages/<stem>--<hash12>/page-0001.png`) so every
     electronic clerk stamp, seal, bookmark, checkbox, and signature stays auditable.
  3. Native PDF text extraction via PyMuPDF (`fitz`) with automatic RapidOCR PP-OCRv4 fallback
     on scanned/image-only pages (plus optional local GPU VLM via Roshi Model Manager / Ollama).
  4. Dynamic, zero-PII caption boilerplate loading from `<TWiN/Roshi-MCP>/shared/caption_skip_patterns.txt`.
  5. SHA-256 content+config cache keys, per-document `manifest.json`, direct-PDF read-only corpus
     verification, and SQLite FTS5 page-level indexing for calibrated local Decisions search.
"""

from __future__ import annotations

import datetime as dt
import gc
import hashlib
import json
import os
import re
import threading
import time
import unicodedata
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from .config import get_shared_dir
from .resources import (
    apply_process_limits,
    build_bounded_rapidocr,
    detect_ort_execution_providers,
    resolve_resource_budget,
    resource_snapshot,
    wait_for_headroom,
)

CONVERTER_VERSION = "2.1.0"
MANIFEST_SCHEMA_VERSION = 2
MARKER_PREFIX = "roshi-truefiling-markdown manifest:"
NO_TEXT_MARKER = "[No text was produced. Inspect the linked rendered page image or source PDF.]"

_OCR_SINGLETON_LOCK = threading.Lock()
_OCR_SINGLETON: Any = None
_OCR_INIT_ERROR: str | None = None


@dataclass(frozen=True)
class ConversionConfig:
    render_dpi: int = 200
    engine: str = "hybrid"  # "hybrid" | "deterministic"
    ocr_all_pages: bool = False
    save_rendered_pages: bool = True
    converter_version: str = CONVERTER_VERSION

    def cache_dict(self) -> dict[str, Any]:
        return asdict(self)


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def load_shared_caption_skip_patterns() -> list[str]:
    """Load optional user-defined caption skip regex patterns from `<TWiN/Roshi-MCP>/shared/caption_skip_patterns.txt`."""
    path = get_shared_dir() / "caption_skip_patterns.txt"
    if not path.is_file():
        return []
    out: list[str] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s and not s.startswith("#"):
                out.append(s)
    except Exception:
        pass
    return out


def clean_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u00a0", " ")
    text = text.replace("\ufb00", "ff").replace("\ufb01", "fi").replace("\ufb02", "fl")
    return text.strip()


def safe_stem(name: str, max_length: int = 64) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (name or "document").strip()).strip("_.")
    return (cleaned[:max_length] or "document")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _get_ocr_engine(threads_per_worker: int = 2) -> Any:
    global _OCR_SINGLETON, _OCR_INIT_ERROR
    if _OCR_SINGLETON is not None:
        return _OCR_SINGLETON
    if _OCR_INIT_ERROR is not None:
        return None
    with _OCR_SINGLETON_LOCK:
        if _OCR_SINGLETON is not None:
            return _OCR_SINGLETON
        try:
            _OCR_SINGLETON = build_bounded_rapidocr(threads_per_worker=threads_per_worker)
            return _OCR_SINGLETON
        except Exception as exc:
            _OCR_INIT_ERROR = str(exc)
            return None


def converter_doctor() -> dict[str, Any]:
    """Check installed local PDF & OCR runtime capabilities."""
    fitz_ok = False
    fitz_ver = ""
    try:
        import fitz  # type: ignore

        fitz_ok = True
        fitz_ver = getattr(fitz, "__doc__", "")[:48]
    except Exception:
        pass
    ort = detect_ort_execution_providers()
    rapid_ok = False
    try:
        import rapidocr_onnxruntime  # noqa: F401

        rapid_ok = True
    except Exception:
        pass
    return {
        "converter_version": CONVERTER_VERSION,
        "pymupdf_installed": fitz_ok,
        "pymupdf_info": fitz_ver,
        "rapidocr_installed": rapid_ok,
        "onnxruntime_providers": ort,
        "shared_caption_skip_patterns_count": len(load_shared_caption_skip_patterns()),
    }


def _extract_stamp_hint(text: str) -> str:
    """Detect common appellate & trial court electronic filing stamp lines."""
    if not text:
        return ""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    hits: list[str] = []
    for ln in lines[:24]:
        low = ln.lower()
        if any(k in low for k in ("electronically filed", "court of appeal", "supreme court", "filed", "truefiling")):
            if len(ln) <= 140:
                hits.append(ln)
            if len(hits) >= 3:
                break
    return " | ".join(hits)


def convert_pdf_to_markdown(
    pdf_path: str | Path,
    output_dir: str | Path,
    *,
    output_filename: str = "",
    config: ConversionConfig | None = None,
    metadata: dict[str, Any] | None = None,
    overwrite: bool = False,
    resource_profile: str = "balanced",
) -> dict[str, Any]:
    """Convert a single court PDF into auditable Markdown + manifest.json + optional page PNGs."""
    try:
        import fitz  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "PyMuPDF (`pymupdf`) is required for PDF conversion. Install with `pip install 'roshi-truefiling-mcp[ocr]'`."
        ) from exc

    budget = resolve_resource_budget(resource_profile)
    apply_process_limits(budget)

    pdf_file = Path(pdf_path).expanduser().resolve()
    if not pdf_file.is_file():
        raise FileNotFoundError(f"PDF not found: {pdf_file}")
    out_dir = Path(output_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    cfg = config or ConversionConfig()
    meta = dict(metadata or {})

    pdf_sha = _sha256_file(pdf_file)
    cache_h = hashlib.sha256()
    cache_h.update(pdf_sha.encode("ascii"))
    cache_h.update(b"\x00roshi-truefiling-pdf-md-v2\x00")
    cache_h.update(json.dumps(cfg.cache_dict(), sort_keys=True).encode("utf-8"))
    cache_key = cache_h.hexdigest()

    md_name = output_filename or f"{safe_stem(pdf_file.stem)}.md"
    if not md_name.lower().endswith(".md"):
        md_name += ".md"
    md_path = out_dir / md_name
    manifest_path = md_path.with_suffix(".manifest.json")

    if not overwrite and md_path.is_file() and manifest_path.is_file():
        try:
            prev = json.loads(manifest_path.read_text(encoding="utf-8"))
            if prev.get("cache_key") == cache_key and prev.get("source_sha256") == pdf_sha:
                return {
                    "markdown_path": str(md_path),
                    "manifest_path": str(manifest_path),
                    "markdown_sha256": str(prev.get("markdown_sha256") or _sha256_file(md_path)),
                    "source_sha256": pdf_sha,
                    "page_count": int(prev.get("page_count") or 0),
                    "stamp_summary": str(prev.get("stamp_summary") or ""),
                    "engine_used": str(prev.get("engine_used") or cfg.engine),
                    "skipped_cached": True,
                    "pages": prev.get("pages") or [],
                }
        except Exception:
            pass

    render_dir = out_dir / "_rendered_pages" / f"{safe_stem(pdf_file.stem, 48)}--{cache_key[:12]}"
    if cfg.save_rendered_pages:
        render_dir.mkdir(parents=True, exist_ok=True)

    ocr_engine = _get_ocr_engine(threads_per_worker=budget.threads_per_worker) if cfg.engine != "deterministic" else None
    pages_out: list[dict[str, Any]] = []
    md_lines: list[str] = [
        f"<!-- {MARKER_PREFIX} {manifest_path.name} -->",
        f"# {meta.get('title') or pdf_file.stem}",
        "",
        f"- **Source PDF:** `{pdf_file.name}` (`sha256:{pdf_sha[:16]}…`)",
        f"- **Portal:** TrueFiling 3.0",
    ]
    if meta.get("case_number"):
        md_lines.append(f"- **Case Number:** `{meta['case_number']}`")
    if meta.get("court_name"):
        md_lines.append(f"- **Court:** {meta['court_name']}")
    if meta.get("filing_id"):
        md_lines.append(f"- **Filing ID:** `{meta['filing_id']}`")
    md_lines.append(f"- **Converter:** `roshi-truefiling-mcp v{CONVERTER_VERSION}` · engine `{cfg.engine}`")
    md_lines.append("")

    stamp_summary = ""
    doc = fitz.open(str(pdf_file))
    try:
        page_count = len(doc)
        for idx in range(page_count):
            pno = idx + 1
            page = doc[idx]
            native_text = clean_text(page.get_text("text") or "")
            img_path_str = ""

            if cfg.save_rendered_pages or (not native_text or cfg.ocr_all_pages):
                scale = max(1.0, cfg.render_dpi / 72.0)
                pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
                img_file = render_dir / f"page-{pno:04d}.png"
                if cfg.save_rendered_pages:
                    pix.save(str(img_file))
                    img_path_str = str(img_file)
                if ocr_engine is not None and (cfg.ocr_all_pages or len(native_text) < 40):
                    try:
                        ocr_res, _ = ocr_engine(str(img_file) if img_file.is_file() else pix.tobytes("png"))
                        if ocr_res:
                            ocr_text = clean_text("\n".join(str(item[1]) for item in ocr_res if len(item) >= 2))
                            if len(ocr_text) > len(native_text):
                                native_text = ocr_text
                    except Exception:
                        pass
                del pix

            page_stamp = _extract_stamp_hint(native_text) if pno <= 2 else ""
            if page_stamp and not stamp_summary:
                stamp_summary = page_stamp

            pages_out.append(
                {
                    "page_number": pno,
                    "text": native_text,
                    "stamp_text": page_stamp,
                    "image_path": img_path_str,
                }
            )
            md_lines.append(f"## Page {pno}")
            if page_stamp:
                md_lines.append(f"> **Stamp:** {page_stamp}")
            md_lines.append("")
            md_lines.append(native_text or NO_TEXT_MARKER)
            md_lines.append("")
    finally:
        doc.close()
        gc.collect()

    md_text = "\n".join(md_lines)
    md_path.write_text(md_text, encoding="utf-8")
    md_sha = _sha256_file(md_path)
    manifest = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "converter_version": CONVERTER_VERSION,
        "cache_key": cache_key,
        "source_pdf": str(pdf_file),
        "source_sha256": pdf_sha,
        "markdown_path": str(md_path),
        "markdown_sha256": md_sha,
        "page_count": len(pages_out),
        "stamp_summary": stamp_summary,
        "engine_used": cfg.engine,
        "converted_at": _now_iso(),
        "metadata": meta,
        "pages": [{"page_number": p["page_number"], "stamp_text": p["stamp_text"], "image_path": p["image_path"]} for p in pages_out],
    }
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    return {
        "markdown_path": str(md_path),
        "manifest_path": str(manifest_path),
        "markdown_sha256": md_sha,
        "source_sha256": pdf_sha,
        "page_count": len(pages_out),
        "stamp_summary": stamp_summary,
        "engine_used": cfg.engine,
        "skipped_cached": False,
        "pages": pages_out,
    }


def download_and_convert_vault_documents(
    vault: Any,
    *,
    case_number: str = "",
    limit: int = 100,
    overwrite: bool = False,
    resource_profile: str = "balanced",
    config: ConversionConfig | None = None,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Batch-convert vaulted TrueFiling PDFs into auditable Markdown & FTS5 page indexes."""
    t0 = time.perf_counter()
    budget = resolve_resource_budget(resource_profile)
    apply_process_limits(budget)
    docs = vault.list_documents(case_number=case_number, limit=max(1, int(limit)))
    stats: dict[str, Any] = {
        "status": "running",
        "resource_profile": budget.profile,
        "resources": resource_snapshot(budget),
        "total_target_docs": len(docs),
        "processed": 0,
        "converted_now": 0,
        "already_converted": 0,
        "missing_pdf": 0,
        "conversion_errors": 0,
        "total_pages_indexed": 0,
        "errors": [],
    }
    cancelled = False

    for row in docs:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break
        hr = wait_for_headroom(budget, max_wait_seconds=12.0, cancel_event=cancel_event)
        if hr.get("cancelled"):
            cancelled = True
            break

        lp = str(row.get("local_path") or "")
        pdf_file = Path(lp) if lp else None
        if not pdf_file or not pdf_file.is_file() or not pdf_file.read_bytes()[:5].startswith(b"%PDF"):
            stats["missing_pdf"] += 1
            stats["processed"] += 1
            continue

        fid = str(row.get("filing_id") or "")
        did = str(row.get("doc_id") or "")
        cat = str(row.get("category") or "file_stamped")
        cnum = str(row.get("case_number") or "")
        md_dir = vault.filing_docs_dir(cnum, fid, "markdown")
        try:
            conv = convert_pdf_to_markdown(
                pdf_file,
                md_dir,
                config=config,
                metadata={
                    "title": str(row.get("title") or pdf_file.stem),
                    "filing_id": fid,
                    "case_number": cnum,
                    "court_name": str(row.get("court_name") or ""),
                },
                overwrite=overwrite,
                resource_profile=budget.profile,
            )
            vault.upsert_document(
                fid,
                {
                    "doc_id": did,
                    "category": cat,
                    "markdown_path": conv["markdown_path"],
                    "manifest_path": conv["manifest_path"],
                    "markdown_sha256": conv["markdown_sha256"],
                    "page_count": conv["page_count"],
                    "stamp_summary": conv["stamp_summary"],
                    "converter_engine": conv["engine_used"],
                    "converted_at": _now_iso(),
                },
            )
            pages = conv.get("pages") or []
            if pages and any("text" in p for p in pages):
                vault.upsert_document_pages(
                    filing_id=fid,
                    doc_id=did,
                    category=cat,
                    case_number=cnum,
                    pages=pages,
                    markdown_path=conv["markdown_path"],
                )
                stats["total_pages_indexed"] += len(pages)
            if conv.get("skipped_cached"):
                stats["already_converted"] += 1
            else:
                stats["converted_now"] += 1
        except Exception as exc:
            stats["conversion_errors"] += 1
            if len(stats["errors"]) < 30:
                stats["errors"].append(f"filing {fid} doc {did}: {exc}")

        stats["processed"] += 1
        if progress_cb:
            progress_cb(dict(stats))

    stats["status"] = "cancelled" if cancelled else "completed"
    stats["elapsed_seconds"] = round(time.perf_counter() - t0, 2)
    stats["resources"] = resource_snapshot(budget)
    return stats


def verify_vault_markdown(vault: Any, *, case_number: str = "", limit: int = 500) -> dict[str, Any]:
    """Read-only SHA-256 & manifest verifier across all converted PDFs in the TrueFiling vault."""
    docs = vault.list_documents(case_number=case_number, limit=max(1, int(limit)))
    checked = 0
    verified = 0
    missing_pdf = 0
    missing_md = 0
    failures: list[dict[str, Any]] = []
    for r in docs:
        lp = str(r.get("local_path") or "")
        mp = str(r.get("markdown_path") or "")
        if not lp or not Path(lp).is_file():
            missing_pdf += 1
            continue
        if not mp or not Path(mp).is_file():
            missing_md += 1
            failures.append({"filing_id": r["filing_id"], "doc_id": r["doc_id"], "issue": "Markdown not generated"})
            continue
        checked += 1
        man_p = Path(mp).with_suffix(".manifest.json")
        if man_p.is_file():
            try:
                man = json.loads(man_p.read_text(encoding="utf-8"))
                if man.get("source_sha256") == _sha256_file(Path(lp)):
                    verified += 1
                else:
                    failures.append({"filing_id": r["filing_id"], "doc_id": r["doc_id"], "issue": "Source PDF SHA-256 mismatch"})
            except Exception as exc:
                failures.append({"filing_id": r["filing_id"], "doc_id": r["doc_id"], "issue": f"Manifest error: {exc}"})
        else:
            failures.append({"filing_id": r["filing_id"], "doc_id": r["doc_id"], "issue": "Missing manifest.json"})
    return {
        "ok": len(failures) == 0 and missing_pdf == 0 and missing_md == 0,
        "total_docs": len(docs),
        "checked": checked,
        "verified_ok": verified,
        "missing_pdf": missing_pdf,
        "missing_markdown": missing_md,
        "failures": failures[:50],
    }
