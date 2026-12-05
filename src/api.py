"""FastAPI entry point for RBI Regulatory Corpora RAG service.

Provides:
- GET /               → static frontend (served from ./web)
- GET /api/health     → service health and config snapshot
- GET /api/presets    → curated sample queries from golden_set
- POST /api/query     → RAG query with rate limiting and validation

All LLM interactions (Gemini) remain server‑side; API never returns API keys or raw tracebacks.
"""

import os
import json
import time
from pathlib import Path
from typing import Dict, Any, List

from fastapi import FastAPI, Request, HTTPException, status
from fastapi.responses import JSONResponse, FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, validator

# Import the singleton service defined in rag_service.py
from src.rag_service import get_rag_service

app = FastAPI(title="RBI Regulatory Corpora RAG", docs_url=None, redoc_url=None)

# Mount static files (web folder) at root – FastAPI will serve index.html for '/' automatically
web_root = Path(__file__).resolve().parent.parent / "web"
app.mount("/static", StaticFiles(directory=web_root), name="static")

# Simple in‑memory rate limiter: 15 requests per minute per IP
_RATE_LIMIT = 15
_RATE_WINDOW = 60  # seconds
_ip_requests: Dict[str, List[float]] = {}

def _check_rate_limit(ip: str):
    now = time.time()
    timestamps = _ip_requests.get(ip, [])
    # Keep only timestamps within window
    timestamps = [t for t in timestamps if now - t < _RATE_WINDOW]
    if len(timestamps) >= _RATE_LIMIT:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                            detail="Rate limit exceeded: 15 requests per minute")
    timestamps.append(now)
    _ip_requests[ip] = timestamps

# Request model for /api/query
class QueryRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500)

    @validator('question')
    def no_control_chars(cls, v: str):
        if any(ord(c) < 32 and c not in ('\n', '\r', '\t') for c in v):
            raise ValueError('Question contains disallowed control characters')
        return v.strip()

# Helper to format retrieved chunks for API output
def _format_chunk(chunk: Dict[str, Any], rank: int) -> Dict[str, Any]:
    meta = chunk.get('metadata', {})
    return {
        "rank": rank,
        "score": round(chunk.get('similarity_score', 0.0), 4),
        "clause_number": meta.get('clause_number'),
        "chapter": meta.get('chapter'),
        "section": meta.get('section'),
        "source_doc": meta.get('source_doc'),
        "page_range": f"{meta.get('page_start', '?')}-{meta.get('page_end', '?')}",
        "snippet": chunk.get('text', '')[:200].replace('\n', ' ') + ('...' if len(chunk.get('text', '')) > 200 else ''),
    }

# Endpoints ---------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
async def root():
    """Serve the minimal frontend index.html."""
    index_path = web_root / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Frontend not found")
    return FileResponse(index_path)

@app.get("/api/health")
async def health(request: Request):
    svc = get_rag_service()
    stats = svc.get_stats()
    return {
        "status": "ok",
        "collection": stats["active_collection"],
        "chunk_count": stats["collections"].get(stats["active_collection"], 0),
        "top_k": svc.default_top_k,
        "refusal_threshold": svc.refusal_thresholds.get(svc.default_mode, 0.52),
        "benchmark": svc.get_benchmark_summary(),
    }

@app.get("/api/presets")
async def presets():
    svc = get_rag_service()
    # Return a small curated subset (first 8 of each type) for quick UI use
    all = svc.get_presets()
    curated: List[Dict[str, Any]] = []
    type_counts: Dict[str, int] = {}
    for item in all:
        t = item.get("type", "")
        cnt = type_counts.get(t, 0)
        if cnt < 8:
            curated.append({"id": item["id"], "question": item["question"], "type": t})
            type_counts[t] = cnt + 1
    return {"presets": curated}

@app.post("/api/query")
async def query_endpoint(req: QueryRequest, request: Request):
    client_ip = request.client.host
    _check_rate_limit(client_ip)

    svc = get_rag_service()
    # Force use of production defaults: rbi_recursive, dense, top_k=3, 0.52 threshold
    result = svc.query(
        question=req.question,
        collection_name="rbi_recursive",
        retrieval_mode="dense",
        top_k=svc.default_top_k,
        refusal_threshold=svc.refusal_thresholds.get("dense", 0.52),
        use_llm=False,
    )

    # Prepare response payload
    formatted_chunks = [_format_chunk(c, i + 1) for i, c in enumerate(result["retrieved_chunks"][:3])]
    payload = {
        "question": result["question"],
        "answer": result["answer"],
        "abstained": result["is_refusal"],
        "abstention_reason": result.get("refusal_reason"),
        "grounding_verified": result.get("grounding_verified", not result["is_refusal"]),
        "top_score": round(result["top_score"], 4),
        "latency_ms": result["latency_ms"],
        "citations": result["citations"],
        "top_chunks": formatted_chunks,
    }
    return JSONResponse(content=payload)

# Ensure the GEMINI_API_KEY stays server‑side – we never expose it.
# The service is ready to be launched with:
#   uvicorn src.api:app --host 0.0.0.0 --port 8000
