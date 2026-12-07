"""100% Local Calibrated Decisions-Style Search over Converted TrueFiling Court Filings.

Two-stage local, zero-cloud, zero-API-fee architecture:
  1. Stage 1 — Fast SQLite FTS5 BM25 retrieval across indexed court document pages (`document_pages_fts`),
     enriched with generic legal/appellate query expansion (briefs, writs, motions, clerk rejections,
     fee waivers, service proofs, orders, sanctions, timeliness).
  2. Stage 2 — Optional calibrated scoring via local open-weight decision models discovered through
     **Roshi Model Manager** (`https://roshi.models.local`), **Roshi Environment MCP**
     (`https://roshi.env.local`), local **llama.cpp**, **vLLM**, or **Ollama** — degrading cleanly
     to fast zero-model BM25 ranked excerpts whenever no local model is running.
"""

from __future__ import annotations

import json
import os
import re
import urllib.request
from typing import Any

from .roshi_ecosystem import MODEL_MANAGER_URL, get_local_opener

DEFAULT_OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
if not DEFAULT_OLLAMA_URL.startswith(("http://", "https://")):
    DEFAULT_OLLAMA_URL = f"http://{DEFAULT_OLLAMA_URL}"
DEFAULT_LLAMACPP_URL = os.environ.get("ROSHI_LLAMACPP_URL", "http://127.0.0.1:8080").rstrip("/")
DEFAULT_VLLM_URL = os.environ.get("ROSHI_VLLM_URL", "http://127.0.0.1:8000").rstrip("/")

SYSTEMONE_DECISION_MODELS = (
    "karpo", "mammoth", "elephant", "clef", "d3-", "artemis",
    "thx-01", "thx01", "decider", "winnow", "nimble", "tev1", "jev", "luna",
)

# 100% generic legal & appellate concept groups (zero PII / zero personal names)
_LEGAL_CONCEPT_GROUPS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        ("brief", "opening", "respondent", "reply", "appellant", "appellee", "appellate"),
        ("brief", "opening", "respondent", "reply", "appellant", "record", "argument", "appeal"),
    ),
    (
        ("waiver", "indigent", "fee", "fw-001", "fw-003", "pauperis", "hardship"),
        ("waiver", "fee", "indigent", "income", "hardship", "order", "exempt"),
    ),
    (
        ("reject", "rejected", "return", "returned", "clerk", "correction", "deficiency", "defect"),
        ("rejected", "returned", "clerk", "correction", "deficiency", "bookmark", "signature", "caption"),
    ),
    (
        ("service", "eserve", "served", "proof", "pos", "notice"),
        ("service", "served", "proof", "certificate", "electronic", "mail", "notice"),
    ),
    (
        ("stay", "writ", "mandate", "supersedeas", "injunction", "emergency", "extension"),
        ("stay", "writ", "mandate", "supersedeas", "extension", "time", "good cause", "order"),
    ),
)


def is_open_weight_decision_model(name: str, modality: str = "") -> bool:
    if (modality or "").strip().lower() in ("decision", "decisions", "eval", "router"):
        return True
    low = (name or "").strip().lower()
    return any(pat in low for pat in SYSTEMONE_DECISION_MODELS)


def discover_local_decision_models(
    ollama_url: str = DEFAULT_OLLAMA_URL,
    *,
    llamacpp_url: str = DEFAULT_LLAMACPP_URL,
    vllm_url: str = DEFAULT_VLLM_URL,
) -> dict[str, Any]:
    """Discover local open-weight decision models & LLMs via Roshi Model Manager & local runtimes."""
    opener = get_local_opener()
    decision_models: list[dict[str, Any]] = []
    general_models: list[dict[str, Any]] = []
    sources_online: list[str] = []

    for url in (f"{MODEL_MANAGER_URL}/api/v1/instances", "http://127.0.0.1:8780/api/v1/instances"):
        try:
            with opener.open(url, timeout=0.6) as resp:
                if 200 <= resp.status < 300:
                    sources_online.append("roshi-model-manager")
                    data = json.loads(resp.read().decode("utf-8"))
                    for inst in (data.get("instances") if isinstance(data, dict) else data) or []:
                        if not isinstance(inst, dict):
                            continue
                        name = str(inst.get("model_name") or inst.get("display_name") or inst.get("model_id") or "")
                        mod = str(inst.get("modality") or "")
                        if not name:
                            continue
                        entry = {
                            "name": name,
                            "source": "roshi-model-manager",
                            "base_url": str(inst.get("base_url") or inst.get("endpoint") or ""),
                            "modality": mod,
                        }
                        if is_open_weight_decision_model(name, mod):
                            decision_models.append(entry)
                        elif mod.lower() in ("llm", "chat", "text", "vlm", ""):
                            general_models.append(entry)
                    break
        except Exception:
            continue

    for label, url in (("ollama", f"{ollama_url}/api/tags"), ("llama.cpp", f"{llamacpp_url}/v1/models"), ("vllm", f"{vllm_url}/v1/models")):
        try:
            with opener.open(url, timeout=0.45) as resp:
                if 200 <= resp.status < 300:
                    sources_online.append(label)
                    data = json.loads(resp.read().decode("utf-8"))
                    items = data.get("models") if label == "ollama" else data.get("data")
                    for m in items or []:
                        name = str(m.get("name") or m.get("id") or "")
                        if not name:
                            continue
                        entry = {"name": name, "source": label, "base_url": ollama_url if label == "ollama" else (llamacpp_url if label == "llama.cpp" else vllm_url)}
                        if is_open_weight_decision_model(name):
                            decision_models.append(entry)
                        else:
                            general_models.append(entry)
        except Exception:
            continue

    return {
        "sources_online": sorted(set(sources_online)),
        "decision_models": decision_models,
        "general_models": general_models,
        "recommended_backend": "systemone" if decision_models else ("chat" if general_models else "bm25_fallback"),
    }


def _expand_query_terms(query: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9_-]{3,}", (query or "").lower())
    expanded = list(dict.fromkeys(tokens))
    for triggers, synonyms in _LEGAL_CONCEPT_GROUPS:
        if any(t in triggers for t in tokens):
            for s in synonyms[:6]:
                if s not in expanded:
                    expanded.append(s)
    return " OR ".join(expanded[:14]) if expanded else query


def _extract_snippet(text: str, query: str, max_chars: int = 340) -> str:
    clean = re.sub(r"\s+", " ", text or "").strip()
    if len(clean) <= max_chars:
        return clean
    tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9]{3,}", query or "")]
    low = clean.lower()
    pos = -1
    for t in tokens:
        idx = low.find(t)
        if idx != -1:
            pos = idx
            break
    if pos < 0:
        return clean[:max_chars] + "…"
    start = max(0, pos - 90)
    end = min(len(clean), start + max_chars)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(clean) else ""
    return f"{prefix}{clean[start:end]}{suffix}"


def _score_via_local_llm(base_url: str, model_name: str, question: str, passage: str) -> dict[str, Any] | None:
    """Ask a local OpenAI-compatible or Ollama runtime for a structured calibrated relevance score."""
    opener = get_local_opener()
    prompt = (
        "You are a calibrated legal document relevance evaluator. "
        "Return strict JSON only: {\"match\": true|false, \"score\": 0.0..1.0, \"quote\": \"verbatim short quote\"}.\n"
        f"Question: {question}\n"
        f"Document excerpt:\n{passage[:2200]}"
    )
    payload = {
        "model": model_name,
        "temperature": 0,
        "messages": [{"role": "user", "content": prompt}],
    }
    url = f"{base_url.rstrip('/')}/v1/chat/completions"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with opener.open(req, timeout=15.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            content = str(data["choices"][0]["message"]["content"] or "")
            m = re.search(r"\{.*\}", content, re.S)
            if m:
                parsed = json.loads(m.group(0))
                return {
                    "match": bool(parsed.get("match", False)),
                    "score": float(parsed.get("score", 0.5)),
                    "quote": str(parsed.get("quote") or ""),
                }
    except Exception:
        return None
    return None


def decisions_search_documents(
    vault: Any,
    query: str,
    *,
    case_number: str = "",
    limit: int = 12,
    use_local_model: bool = True,
    model_name: str = "",
) -> dict[str, Any]:
    """Run local FTS5 + optional local open-weight decision scoring over vaulted TrueFiling pages."""
    expanded = _expand_query_terms(query)
    candidates = vault.search_document_pages(expanded, case_number=case_number, limit=max(limit * 2, 20))
    if not candidates and expanded != query:
        candidates = vault.search_document_pages(query, case_number=case_number, limit=max(limit * 2, 20))

    discovered = discover_local_decision_models() if use_local_model else {"recommended_backend": "bm25_fallback"}
    chosen_model: dict[str, Any] | None = None
    if use_local_model:
        pool = list(discovered.get("decision_models") or []) + list(discovered.get("general_models") or [])
        if model_name:
            for m in pool:
                if model_name.lower() in m["name"].lower():
                    chosen_model = m
                    break
        elif pool:
            chosen_model = pool[0]

    hits: list[dict[str, Any]] = []
    for row in candidates[: max(1, int(limit))]:
        snippet = _extract_snippet(row.get("text_content", ""), query)
        item: dict[str, Any] = {
            "filing_id": row["filing_id"],
            "doc_id": row["doc_id"],
            "case_number": row.get("case_number", ""),
            "page_number": row["page_number"],
            "stamp_text": row.get("stamp_text", ""),
            "markdown_path": row.get("markdown_path", ""),
            "image_path": row.get("image_path", ""),
            "bm25_score": row.get("bm25_score", 0.0),
            "snippet": snippet,
            "decision_backend": "bm25_fallback",
        }
        if chosen_model and chosen_model.get("base_url"):
            scored = _score_via_local_llm(chosen_model["base_url"], chosen_model["name"], query, row.get("text_content", ""))
            if scored is not None:
                item["decision_backend"] = chosen_model["source"]
                item["decision_model"] = chosen_model["name"]
                item["calibrated_score"] = scored["score"]
                item["decision_match"] = scored["match"]
                if scored["quote"]:
                    item["evidence_quote"] = scored["quote"]
        hits.append(item)

    if any("calibrated_score" in h for h in hits):
        hits.sort(key=lambda x: float(x.get("calibrated_score", 0.0)), reverse=True)

    return {
        "query": query,
        "expanded_query": expanded,
        "case_number": case_number,
        "backend": chosen_model["source"] if chosen_model else "bm25_fallback",
        "model": chosen_model["name"] if chosen_model else "",
        "total_matches": len(hits),
        "matches": hits,
    }
