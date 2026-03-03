#!/usr/bin/env python3
"""
Semantic Memory Service for Claude Code

Local embedding service that stores what Claude learns across sessions
and makes it available via semantic search. Runs on GPU or CPU.

Endpoints:
  POST /ingest   — add a document (deduplicates by content hash)
  POST /query    — semantic search across a collection
  GET  /collections — list all collections
  GET  /stats    — usage metrics
  GET  /health   — health check
  DELETE /collection/{name} — delete a collection
  DELETE /collection/{name}/document/{doc_id} — delete a document
"""

import hashlib
import json
import logging
import os
import sys
import time as _time
from pathlib import Path
from typing import List, Optional, Dict, Any
from datetime import datetime

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import chromadb
from chromadb.config import Settings
from sentence_transformers import SentenceTransformer
import torch

# ── Configuration ──────────────────────────────────────────────
# All paths configurable via environment variables

SMEM_HOME = Path(os.environ.get("SMEM_HOME", Path.home() / ".claude-memory"))
SMEM_HOME.mkdir(parents=True, exist_ok=True)

CHROMA_DIR = Path(os.environ.get("SMEM_CHROMA_DIR", SMEM_HOME / "chromadb"))
CHROMA_DIR.mkdir(parents=True, exist_ok=True)

LOG_DIR = SMEM_HOME / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)

USAGE_LOG = LOG_DIR / "usage.jsonl"
PORT = int(os.environ.get("SMEM_PORT", 8765))
MODEL_NAME = os.environ.get("SMEM_MODEL", "BAAI/bge-large-en-v1.5")

# GPU device: "auto" (detect), "cpu", or "cuda:0", "cuda:1", etc.
DEVICE = os.environ.get("SMEM_DEVICE", "auto")

# Protected collections require ?confirm=NUKE to delete
PROTECTED_COLLECTIONS = set(
    os.environ.get("SMEM_PROTECTED", "memory_personal,memory_project").split(",")
)


def _resolve_device() -> str:
    if DEVICE == "auto":
        return "cuda" if torch.cuda.is_available() else "cpu"
    if DEVICE.startswith("cuda"):
        # e.g. "cuda:1" — set CUDA_VISIBLE_DEVICES so torch sees it as device 0
        if ":" in DEVICE:
            dev_id = DEVICE.split(":")[1]
            os.environ["CUDA_VISIBLE_DEVICES"] = dev_id
        return "cuda"
    return "cpu"


# ── Logging ────────────────────────────────────────────────────

def _log(level: str, msg: str, **extra):
    entry = {"ts": _time.strftime("%Y-%m-%dT%H:%M:%S"), "level": level,
             "module": "semantic-memory", "msg": msg, **extra}
    try:
        with open(USAGE_LOG, "a") as f:
            f.write(json.dumps(entry, default=str) + "\n")
    except Exception:
        pass
    print(f"[{level}] {msg}", file=sys.stderr if level != "INFO" else sys.stdout)


# ── FastAPI App ────────────────────────────────────────────────

app = FastAPI(title="Claude Code Semantic Memory", version="1.0.0")

embedding_model = None
chroma_client = None


class Document(BaseModel):
    content: str
    metadata: Dict[str, Any] = {}
    collection: str = "memory_personal"


class Query(BaseModel):
    query: str
    collection: str = "memory_personal"
    top_k: int = 5
    filters: Optional[Dict[str, Any]] = None


class IngestResponse(BaseModel):
    success: bool
    document_id: str
    collection: str


class QueryResponse(BaseModel):
    results: List[Dict[str, Any]]
    query: str
    collection: str


@app.on_event("startup")
async def startup_event():
    global embedding_model, chroma_client

    device = _resolve_device()
    _log("INFO", "starting semantic memory service",
         device=device, model=MODEL_NAME, chroma_dir=str(CHROMA_DIR))

    if device == "cuda" and torch.cuda.is_available():
        _log("INFO", f"CUDA: {torch.cuda.get_device_name(0)}")
    elif device == "cuda":
        _log("WARNING", "CUDA requested but not available, falling back to CPU")
        device = "cpu"

    embedding_model = SentenceTransformer(MODEL_NAME, device=device)
    _log("INFO", f"embedding model loaded on {embedding_model.device}")

    chroma_client = chromadb.PersistentClient(
        path=str(CHROMA_DIR),
        settings=Settings(anonymized_telemetry=False, allow_reset=True)
    )

    # Create default collections
    for name in ["memory_personal", "memory_project"]:
        chroma_client.get_or_create_collection(
            name=name, metadata={"description": f"Default {name} collection"}
        )

    _log("INFO", "semantic memory service ready", port=PORT)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/")
async def root():
    return {
        "service": "Claude Code Semantic Memory",
        "status": "operational",
        "device": str(embedding_model.device) if embedding_model else "loading",
        "collections": [col.name for col in chroma_client.list_collections()]
            if chroma_client else []
    }


@app.post("/ingest", response_model=IngestResponse)
async def ingest_document(doc: Document):
    """Ingest a document. Deduplicates by content hash."""
    try:
        t0 = _time.time()

        try:
            collection = chroma_client.get_collection(doc.collection)
        except Exception:
            collection = chroma_client.create_collection(
                name=doc.collection,
                metadata={"created_at": datetime.now().isoformat()}
            )

        content_hash = hashlib.sha256(doc.content.encode()).hexdigest()[:16]
        doc_id = f"{doc.collection}_{content_hash}"

        existing = collection.get(ids=[doc_id])
        if existing and existing["ids"]:
            latency_ms = round((_time.time() - t0) * 1000, 1)
            _log("INFO", "duplicate skipped", collection=doc.collection,
                 doc_id=doc_id, latency_ms=latency_ms)
            return IngestResponse(success=True, document_id=doc_id,
                                  collection=doc.collection)

        embedding = embedding_model.encode(doc.content, convert_to_tensor=True)
        embedding_list = embedding.cpu().tolist()

        metadata = doc.metadata.copy()
        metadata["ingested_at"] = datetime.now().isoformat()
        metadata["content_hash"] = content_hash

        collection.add(
            embeddings=[embedding_list],
            documents=[doc.content],
            metadatas=[metadata],
            ids=[doc_id]
        )

        latency_ms = round((_time.time() - t0) * 1000, 1)
        _log("INFO", "ingested", collection=doc.collection,
             doc_id=doc_id, content_len=len(doc.content), latency_ms=latency_ms)
        return IngestResponse(success=True, document_id=doc_id,
                              collection=doc.collection)

    except Exception as e:
        _log("ERROR", f"ingest failed: {e}", collection=doc.collection)
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/query", response_model=QueryResponse)
async def query_memory(query: Query):
    """Semantic search across a collection."""
    try:
        t0 = _time.time()
        collection = chroma_client.get_collection(query.collection)

        query_embedding = embedding_model.encode(query.query, convert_to_tensor=True)
        query_embedding_list = query_embedding.cpu().tolist()

        results = collection.query(
            query_embeddings=[query_embedding_list],
            n_results=query.top_k,
            where=query.filters
        )

        formatted = []
        if results["documents"] and results["documents"][0]:
            for i, doc in enumerate(results["documents"][0]):
                formatted.append({
                    "content": doc,
                    "metadata": results["metadatas"][0][i] if results["metadatas"] else {},
                    "distance": results["distances"][0][i] if results["distances"] else None,
                    "id": results["ids"][0][i] if results["ids"] else None
                })

        latency_ms = round((_time.time() - t0) * 1000, 1)
        _log("INFO", "query", collection=query.collection,
             results=len(formatted), latency_ms=latency_ms)
        return QueryResponse(results=formatted, query=query.query,
                             collection=query.collection)

    except Exception as e:
        _log("ERROR", f"query failed: {e}", collection=query.collection)
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/collections")
async def list_collections():
    collections = chroma_client.list_collections()
    return {
        "collections": [
            {"name": col.name, "count": col.count(), "metadata": col.metadata}
            for col in collections
        ]
    }


@app.get("/stats")
async def usage_stats():
    """Usage stats from the client-side log."""
    log_path = SMEM_HOME / "logs" / "smem_usage.jsonl"
    if not log_path.exists():
        return {"queries": 0, "writes": 0, "errors": 0}

    entries = []
    for line in log_path.read_text().strip().split("\n"):
        if line:
            try:
                entries.append(json.loads(line))
            except Exception:
                pass

    queries = [e for e in entries if e.get("action") in ("query", "query_all")]
    writes = [e for e in entries if e.get("action") == "write"]
    errors = [e for e in entries if "error" in e]

    return {
        "total_calls": len(entries),
        "queries": len(queries),
        "writes": len(writes),
        "errors": len(errors),
        "avg_query_latency_ms": round(
            sum(e.get("latency_ms", 0) for e in queries) / len(queries), 1
        ) if queries else 0,
        "avg_write_latency_ms": round(
            sum(e.get("latency_ms", 0) for e in writes) / len(writes), 1
        ) if writes else 0,
        "recent": entries[-10:],
    }


@app.delete("/collection/{collection_name}")
async def delete_collection(collection_name: str, confirm: str = ""):
    if collection_name in PROTECTED_COLLECTIONS and confirm != "NUKE":
        raise HTTPException(
            status_code=403,
            detail=f"'{collection_name}' is protected. Pass ?confirm=NUKE to force."
        )
    try:
        chroma_client.delete_collection(collection_name)
        _log("WARNING", "collection deleted", collection=collection_name)
        return {"success": True, "message": f"Collection {collection_name} deleted"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.delete("/collection/{collection_name}/document/{doc_id}")
async def delete_document(collection_name: str, doc_id: str):
    try:
        collection = chroma_client.get_collection(collection_name)
        collection.delete(ids=[doc_id])
        return {"success": True, "message": f"Document {doc_id} deleted"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=PORT)
