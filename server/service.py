#!/usr/bin/env python3
"""
Recall - Semantic Memory Service

Local embedding service that stores what your AI tools learn across sessions
and makes it available via semantic search. Runs on GPU or CPU.

Endpoints:
  POST /ingest     - add a document (deduplicates by content hash)
  POST /query      - semantic search across a collection
  GET  /collections - list all collections with counts
  GET  /stats      - usage metrics from JSONL log (legacy)
  GET  /reporting  - structured stats from SQLite reporting DB
  GET  /health     - health check
  DELETE /collection/{name} - delete a collection
  DELETE /collection/{name}/document/{doc_id} - delete a document
"""

import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import sys
import time as _time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import List, Optional, Dict, Any
from datetime import datetime

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import chromadb
from chromadb.config import Settings
from sentence_transformers import SentenceTransformer
import torch

# -- Configuration ---------------------------------------------------------

RECALL_HOME = Path(os.environ.get("RECALL_HOME", Path.home() / ".recall"))
RECALL_HOME.mkdir(parents=True, exist_ok=True)

CHROMA_DIR = Path(os.environ.get("RECALL_CHROMA_DIR", RECALL_HOME / "chromadb"))
CHROMA_DIR.mkdir(parents=True, exist_ok=True)

LOG_DIR = RECALL_HOME / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)

USAGE_LOG = LOG_DIR / "usage.jsonl"
DB_PATH = RECALL_HOME / "recall.db"
PORT = int(os.environ.get("RECALL_PORT", 8765))
MODEL_NAME = os.environ.get("RECALL_MODEL", "BAAI/bge-large-en-v1.5")

DEVICE = os.environ.get("RECALL_DEVICE", "auto")

PROTECTED_COLLECTIONS = set(
    os.environ.get("RECALL_PROTECTED", "memory_personal,memory_project").split(",")
)

DEFAULT_COLLECTIONS = ["memory_personal", "memory_project"]


def _resolve_device() -> str:
    if DEVICE == "auto":
        return "cuda" if torch.cuda.is_available() else "cpu"
    if DEVICE.startswith("cuda"):
        if ":" in DEVICE:
            dev_id = DEVICE.split(":")[1]
            os.environ["CUDA_VISIBLE_DEVICES"] = dev_id
        return "cuda"
    return "cpu"


# -- Logging ---------------------------------------------------------------

log = logging.getLogger("recall")
logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s",
                    stream=sys.stdout)


def _log_jsonl(level: str, msg: str, **extra):
    entry = {"ts": datetime.now().isoformat(), "level": level,
             "module": "recall", "msg": msg, **extra}
    try:
        with open(USAGE_LOG, "a") as f:
            f.write(json.dumps(entry, default=str) + "\n")
    except Exception:
        pass


# -- SQLite Reporting DB ---------------------------------------------------

def _init_reporting_db():
    schema_path = Path(__file__).parent / "schema.sql"
    conn = sqlite3.connect(str(DB_PATH))
    if schema_path.exists():
        conn.executescript(schema_path.read_text())
    conn.close()
    log.info("reporting DB ready: %s", DB_PATH)


def _report(action: str, collection: str, latency_ms: float,
            caller: str = "service", session_id: str = None, **extra):
    """Write to both JSONL (legacy) and SQLite reporting DB."""
    _log_jsonl("INFO", action, collection=collection, latency_ms=latency_ms, **extra)
    try:
        conn = sqlite3.connect(str(DB_PATH))
        conn.execute(
            """INSERT INTO operations (ts, action, collection, caller, session_id,
               latency_ms, status, result_count, top_distance, content_len, topic, error_msg)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (datetime.now().isoformat(), action, collection, caller, session_id,
             round(latency_ms, 1),
             extra.get("status", "success"),
             extra.get("result_count"),
             extra.get("top_distance"),
             extra.get("content_len"),
             extra.get("topic"),
             extra.get("error_msg"))
        )
        conn.commit()
        conn.close()
    except Exception:
        pass


# -- FastAPI App -----------------------------------------------------------

embedding_model = None
chroma_client = None


@asynccontextmanager
async def lifespan(app):
    global embedding_model, chroma_client

    _init_reporting_db()

    device = _resolve_device()
    log.info("starting recall (device=%s, model=%s)", device, MODEL_NAME)

    if device == "cuda" and torch.cuda.is_available():
        log.info("CUDA: %s", torch.cuda.get_device_name(0))
    elif device == "cuda":
        log.warning("CUDA requested but not available, falling back to CPU")
        device = "cpu"

    embedding_model = SentenceTransformer(MODEL_NAME, device=device)
    log.info("embedding model loaded on %s", embedding_model.device)

    chroma_client = chromadb.PersistentClient(
        path=str(CHROMA_DIR),
        settings=Settings(anonymized_telemetry=False, allow_reset=True)
    )

    for name in DEFAULT_COLLECTIONS:
        chroma_client.get_or_create_collection(
            name=name, metadata={"description": f"Default {name} collection"}
        )

    _snapshot_collections()
    log.info("recall ready on port %d", PORT)
    yield
    log.info("recall shutting down")


app = FastAPI(title="Recall", version="2.0.0", lifespan=lifespan)


def _snapshot_collections():
    try:
        conn = sqlite3.connect(str(DB_PATH))
        for col in chroma_client.list_collections():
            conn.execute(
                "INSERT INTO collection_snapshots (collection, doc_count) VALUES (?, ?)",
                (col.name, col.count())
            )
        conn.commit()
        conn.close()
    except Exception:
        pass


# -- Models ----------------------------------------------------------------

class Document(BaseModel):
    content: str
    metadata: Dict[str, Any] = {}
    collection: str = "memory_personal"


class Query(BaseModel):
    query: str
    collection: str = "memory_personal"
    top_k: int = 5
    filters: Optional[Dict[str, Any]] = None
    rerank: bool = False  # Enable hybrid reranking with keyword boost + source diversity


class IngestResponse(BaseModel):
    success: bool
    document_id: str
    collection: str


class QueryResponse(BaseModel):
    results: List[Dict[str, Any]]
    query: str
    collection: str


# -- Reranking -------------------------------------------------------------

# Stopwords for keyword extraction (common English words that add no signal)
_STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "but", "in", "on", "at", "to", "for",
    "of", "with", "by", "from", "is", "it", "this", "that", "was", "are",
    "be", "been", "being", "have", "has", "had", "do", "does", "did",
    "will", "would", "could", "should", "may", "might", "can", "shall",
    "not", "no", "so", "if", "as", "we", "he", "she", "they", "i", "you",
    "me", "my", "our", "your", "its", "their", "what", "which", "who",
    "when", "where", "how", "all", "each", "every", "both", "few", "more",
    "most", "other", "some", "such", "than", "too", "very", "just", "about",
})


def _extract_keywords(text: str) -> set[str]:
    """Extract meaningful keywords from text (lowercase, stopword-filtered, len>2)."""
    words = re.findall(r'[a-z0-9]+', text.lower())
    return {w for w in words if len(w) > 2 and w not in _STOPWORDS}


def _rerank_results(results: list[dict], query_text: str,
                    quality_gate: float = 1.5,
                    diversity_penalty: float = 0.85) -> list[dict]:
    """Rerank results with hybrid scoring: semantic + keyword boost + source diversity.

    ChromaDB uses L2 distance (lower = better). We compute a combined score
    that rewards keyword overlap and penalizes source clustering.

    Args:
        results: List of dicts with content, distance, metadata, id
        query_text: Original query string
        quality_gate: Max L2 distance to keep (higher = more permissive)
        diversity_penalty: Multiplier applied per repeated source (0.85 = 15% penalty each time)
    """
    if not results:
        return results

    # Extract query keywords
    query_kw = _extract_keywords(query_text)
    if not query_kw:
        # No meaningful keywords — just apply quality gate
        return [r for r in results if r.get("distance", 999) < quality_gate]

    scored = []
    for r in results:
        dist = r.get("distance", 999)
        if dist >= quality_gate:
            continue

        content = r.get("content", "")
        content_kw = _extract_keywords(content)

        # Keyword overlap boost: what fraction of query keywords appear in content
        if query_kw:
            overlap = len(query_kw & content_kw) / len(query_kw)
            kw_boost = math.sqrt(overlap) * 0.1 * (1 / max(dist, 0.01))
        else:
            kw_boost = 0

        # Direct term match: check for longer query terms in content
        content_lower = content.lower()
        long_terms = [t for t in query_kw if len(t) > 3]
        if long_terms:
            term_hits = sum(1 for t in long_terms if t in content_lower)
            term_ratio = term_hits / len(long_terms)
            term_boost = math.sqrt(term_ratio) * 0.075 * (1 / max(dist, 0.01))
        else:
            term_boost = 0

        # Combined score (lower = better, so we subtract boosts from distance)
        combined = dist - kw_boost - term_boost
        r["_rerank_score"] = combined
        scored.append(r)

    # Sort by reranked score
    scored.sort(key=lambda x: x["_rerank_score"])

    # Apply source diversity penalty
    source_counts: dict[str, int] = {}
    diversified = []
    for r in scored:
        # Use collection as source, or metadata source field
        source = r.get("collection", r.get("metadata", {}).get("topic", "unknown"))
        count = source_counts.get(source, 0)
        if count > 0:
            r["_rerank_score"] *= (1 / (diversity_penalty ** count))
        source_counts[source] = count + 1
        diversified.append(r)

    # Re-sort after diversity penalty
    diversified.sort(key=lambda x: x["_rerank_score"])

    # Clean up internal scoring fields
    for r in diversified:
        r.pop("_rerank_score", None)

    return diversified


# -- Endpoints -------------------------------------------------------------

@app.get("/health")
async def health():
    return {"status": "ok", "service": "recall"}


@app.get("/")
async def root():
    return {
        "service": "Recall",
        "version": "2.0.0",
        "status": "operational",
        "device": str(embedding_model.device) if embedding_model else "loading",
        "collections": [col.name for col in chroma_client.list_collections()]
            if chroma_client else []
    }


@app.post("/ingest", response_model=IngestResponse)
async def ingest_document(doc: Document):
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
            _report("ingest", doc.collection, latency_ms,
                    status="duplicate", content_len=len(doc.content))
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
        _report("ingest", doc.collection, latency_ms,
                content_len=len(doc.content), topic=doc.metadata.get("topic"))
        log.info("ingested %d chars into %s (%.1fms)",
                 len(doc.content), doc.collection, latency_ms)
        return IngestResponse(success=True, document_id=doc_id,
                              collection=doc.collection)

    except Exception as e:
        _report("ingest", doc.collection, 0, status="error", error_msg=str(e))
        log.error("ingest failed: %s", e)
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/query", response_model=QueryResponse)
async def query_memory(query: Query):
    try:
        t0 = _time.time()
        collection = chroma_client.get_collection(query.collection)

        query_embedding = embedding_model.encode(query.query, convert_to_tensor=True)
        query_embedding_list = query_embedding.cpu().tolist()

        # Fetch extra results when reranking to give the reranker headroom
        fetch_k = query.top_k * 3 if query.rerank else query.top_k

        results = collection.query(
            query_embeddings=[query_embedding_list],
            n_results=fetch_k,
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

        # Apply hybrid reranking if requested
        if query.rerank and formatted:
            formatted = _rerank_results(formatted, query.query)
            formatted = formatted[:query.top_k]

        latency_ms = round((_time.time() - t0) * 1000, 1)
        top_dist = formatted[0]["distance"] if formatted else None
        _report("query", query.collection, latency_ms,
                result_count=len(formatted), top_distance=top_dist,
                reranked=query.rerank)
        return QueryResponse(results=formatted, query=query.query,
                             collection=query.collection)

    except Exception as e:
        _report("query", query.collection, 0, status="error", error_msg=str(e))
        log.error("query failed: %s", e)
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


@app.get("/reporting")
async def reporting(days: int = 7):
    """Structured reporting from SQLite DB."""
    try:
        conn = sqlite3.connect(str(DB_PATH))
        conn.row_factory = sqlite3.Row
        c = conn.cursor()

        cutoff = f"datetime('now', '-{days} days')"

        c.execute(f"""
            SELECT action, COUNT(*) as count, ROUND(AVG(latency_ms), 1) as avg_latency,
                   COUNT(CASE WHEN status = 'error' THEN 1 END) as errors,
                   COUNT(CASE WHEN status = 'duplicate' THEN 1 END) as duplicates
            FROM operations WHERE ts > {cutoff}
            GROUP BY action
        """)
        by_action = {row["action"]: dict(row) for row in c.fetchall()}

        c.execute(f"SELECT COUNT(*) FROM operations WHERE ts > {cutoff}")
        total = c.fetchone()[0]

        c.execute(f"""
            SELECT collection, COUNT(*) as count
            FROM operations WHERE ts > {cutoff}
            GROUP BY collection ORDER BY count DESC
        """)
        by_collection = {row["collection"]: row["count"] for row in c.fetchall()}

        c.execute(f"""
            SELECT caller, COUNT(*) as count
            FROM operations WHERE ts > {cutoff}
            GROUP BY caller ORDER BY count DESC
        """)
        by_caller = {row["caller"]: row["count"] for row in c.fetchall()}

        c.execute(f"""
            SELECT hook_type, COUNT(*) as count,
                   SUM(memories_written) as total_writes,
                   SUM(decisions_extracted) as total_decisions
            FROM hook_events WHERE ts > {cutoff}
            GROUP BY hook_type
        """)
        hooks = {row["hook_type"]: dict(row) for row in c.fetchall()}

        c.execute(f"""
            SELECT date(ts) as day, COUNT(*) as ops,
                   COUNT(CASE WHEN action = 'query' THEN 1 END) as queries,
                   COUNT(CASE WHEN action = 'ingest' THEN 1 END) as writes
            FROM operations WHERE ts > {cutoff}
            GROUP BY date(ts) ORDER BY day
        """)
        daily = [dict(row) for row in c.fetchall()]

        c.execute(f"""
            SELECT ts, action, collection, error_msg
            FROM operations WHERE status = 'error' AND ts > {cutoff}
            ORDER BY ts DESC LIMIT 5
        """)
        recent_errors = [dict(row) for row in c.fetchall()]

        c.execute("""
            SELECT collection, doc_count, ts
            FROM collection_snapshots
            WHERE id IN (SELECT MAX(id) FROM collection_snapshots GROUP BY collection)
        """)
        collection_sizes = {row["collection"]: {"count": row["doc_count"], "as_of": row["ts"]}
                           for row in c.fetchall()}

        conn.close()

        return {
            "period_days": days,
            "total_operations": total,
            "by_action": by_action,
            "by_collection": by_collection,
            "by_caller": by_caller,
            "hooks": hooks,
            "daily_trend": daily,
            "recent_errors": recent_errors,
            "collection_sizes": collection_sizes,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/stats")
async def usage_stats():
    """Legacy: usage stats from JSONL log."""
    if not USAGE_LOG.exists():
        return {"queries": 0, "writes": 0, "errors": 0}

    entries = []
    for line in USAGE_LOG.read_text().strip().split("\n"):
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
        log.warning("collection deleted: %s", collection_name)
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
