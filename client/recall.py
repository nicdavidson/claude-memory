"""
Recall - Semantic memory client for Claude Code.

Usage:
    from recall import query, query_all, write, stats

    results = query("what happened with the auth bug?")
    results = query("deployment patterns", collection="memory_project", top_k=3)
    results = query_all("deployment patterns")

    write("Fixed CORS by adding origin whitelist to middleware",
          topic="bug-fix", tags=["api", "cors"])

    stats()
"""

import json
import os
import sqlite3
import time
import requests
from datetime import datetime
from pathlib import Path
from typing import Optional

RECALL_HOME = Path(os.environ.get("RECALL_HOME", Path.home() / ".recall"))
SERVICE_URL = os.environ.get("RECALL_URL", "http://localhost:8765")
USAGE_LOG = RECALL_HOME / "logs" / "usage.jsonl"
USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
DB_PATH = RECALL_HOME / "recall.db"

DEFAULT_PERSONAL = os.environ.get("RECALL_PERSONAL", "memory_personal")
DEFAULT_PROJECT = os.environ.get("RECALL_PROJECT", "memory_project")

_CALLER = os.environ.get("RECALL_CALLER", os.environ.get("USER", "unknown"))
_SESSION_ID = f"{_CALLER}_{int(time.time())}"


def _log_usage(action: str, collection: str, latency_ms: float, **extra):
    entry = {
        "ts": datetime.now().isoformat(),
        "action": action,
        "collection": collection,
        "latency_ms": round(latency_ms, 1),
        "caller": _CALLER,
        "session": _SESSION_ID,
        **extra,
    }
    try:
        with open(USAGE_LOG, "a") as f:
            f.write(json.dumps(entry, default=str) + "\n")
    except Exception:
        pass


def query(question: str, collection: str = None, top_k: int = 5) -> list[dict]:
    """Query semantic memory. Returns list of dicts with content, metadata, distance."""
    if collection is None:
        collection = DEFAULT_PERSONAL
    t0 = time.time()
    try:
        r = requests.post(
            f"{SERVICE_URL}/query",
            json={"query": question, "collection": collection, "top_k": top_k},
            timeout=10,
        )
        latency = (time.time() - t0) * 1000
        r.raise_for_status()
        results = r.json().get("results", [])
        _log_usage("query", collection, latency,
                   question=question[:200], result_count=len(results),
                   top_distance=results[0]["distance"] if results else None)
        return results
    except requests.exceptions.ConnectionError:
        _log_usage("query", collection, 0, error="connection_refused",
                   question=question[:200])
        print("[recall] Service not reachable at", SERVICE_URL)
        return []
    except Exception as e:
        latency = (time.time() - t0) * 1000
        _log_usage("query", collection, latency, error=str(e),
                   question=question[:200])
        print(f"[recall] Query failed: {e}")
        return []


def write(content: str, collection: str = None,
          topic: str = "general", tags: Optional[list[str]] = None,
          metadata: Optional[dict] = None) -> Optional[str]:
    """Write to semantic memory. Returns document ID on success."""
    if collection is None:
        collection = DEFAULT_PERSONAL
    meta = {"type": "lesson", "topic": topic}
    if tags:
        meta["tags"] = ",".join(tags)
    if metadata:
        meta.update(metadata)

    t0 = time.time()
    try:
        r = requests.post(
            f"{SERVICE_URL}/ingest",
            json={"content": content, "collection": collection, "metadata": meta},
            timeout=10,
        )
        latency = (time.time() - t0) * 1000
        r.raise_for_status()
        doc_id = r.json().get("document_id")
        _log_usage("write", collection, latency,
                   content_len=len(content), topic=topic, doc_id=doc_id)
        return doc_id
    except requests.exceptions.ConnectionError:
        _log_usage("write", collection, 0, error="connection_refused",
                   content_len=len(content))
        print("[recall] Service not reachable at", SERVICE_URL)
        return None
    except Exception as e:
        latency = (time.time() - t0) * 1000
        _log_usage("write", collection, latency, error=str(e),
                   content_len=len(content))
        print(f"[recall] Write failed: {e}")
        return None


def query_all(question: str, collections: Optional[list[str]] = None,
              top_k: int = 5) -> list[dict]:
    """Query across multiple collections, merge results by distance."""
    if collections is None:
        collections = [DEFAULT_PERSONAL, DEFAULT_PROJECT]

    all_results = []
    t0 = time.time()
    for col in collections:
        try:
            r = requests.post(
                f"{SERVICE_URL}/query",
                json={"query": question, "collection": col, "top_k": top_k},
                timeout=10,
            )
            r.raise_for_status()
            for result in r.json().get("results", []):
                result["collection"] = col
                all_results.append(result)
        except Exception:
            pass

    latency = (time.time() - t0) * 1000
    all_results.sort(key=lambda x: x.get("distance", 999))
    merged = all_results[:top_k]

    _log_usage("query_all", ",".join(collections), latency,
               question=question[:200], result_count=len(merged),
               top_distance=merged[0]["distance"] if merged else None)

    return merged


def stats(days: int = 7):
    """Print usage stats. Uses SQLite reporting DB if available, falls back to JSONL."""
    if DB_PATH.exists():
        _stats_from_db(days)
    elif USAGE_LOG.exists():
        _stats_from_jsonl(days)
    else:
        print("[recall] No usage data yet.")


def _stats_from_db(days: int):
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    c = conn.cursor()

    c.execute(f"""
        SELECT COUNT(*) as total,
               COUNT(CASE WHEN action = 'query' THEN 1 END) as queries,
               COUNT(CASE WHEN action = 'ingest' THEN 1 END) as writes,
               COUNT(CASE WHEN status = 'error' THEN 1 END) as errors,
               COUNT(CASE WHEN status = 'duplicate' THEN 1 END) as duplicates,
               ROUND(AVG(CASE WHEN action = 'query' THEN latency_ms END), 1) as avg_query_ms,
               ROUND(AVG(CASE WHEN action = 'ingest' THEN latency_ms END), 1) as avg_write_ms
        FROM operations WHERE ts > datetime('now', '-{days} days')
    """)
    row = c.fetchone()

    print(f"[recall] Usage stats (last {days} days):")
    print(f"  Queries:     {row['queries']}  (avg {row['avg_query_ms'] or 0}ms)")
    print(f"  Writes:      {row['writes']}  (avg {row['avg_write_ms'] or 0}ms)")
    print(f"  Duplicates:  {row['duplicates']}")
    print(f"  Errors:      {row['errors']}")
    print(f"  Total:       {row['total']} operations")

    c.execute(f"""
        SELECT collection, COUNT(*) as count
        FROM operations WHERE ts > datetime('now', '-{days} days')
        GROUP BY collection ORDER BY count DESC
    """)
    by_col = {row["collection"]: row["count"] for row in c.fetchall()}
    print(f"  By collection: {by_col}")

    c.execute(f"""
        SELECT caller, COUNT(*) as count
        FROM operations WHERE ts > datetime('now', '-{days} days')
        GROUP BY caller ORDER BY count DESC
    """)
    by_caller = {row["caller"]: row["count"] for row in c.fetchall()}
    print(f"  By caller:     {by_caller}")

    conn.close()


def _stats_from_jsonl(days: int):
    entries = []
    for line in USAGE_LOG.read_text().strip().split("\n"):
        if line:
            try:
                entries.append(json.loads(line))
            except Exception:
                pass

    if not entries:
        print("[recall] No usage entries.")
        return

    cutoff = datetime.now().timestamp() - (days * 86400)
    recent = [e for e in entries
              if datetime.fromisoformat(e["ts"]).timestamp() > cutoff]

    queries = [e for e in recent if e.get("action") in ("query", "query_all")]
    writes = [e for e in recent if e.get("action") == "write"]
    errors = [e for e in recent if "error" in e]

    avg_q = sum(e["latency_ms"] for e in queries) / len(queries) if queries else 0
    avg_w = sum(e["latency_ms"] for e in writes) / len(writes) if writes else 0

    print(f"[recall] Usage stats (last {days} days):")
    print(f"  Queries:  {len(queries)}  (avg {avg_q:.0f}ms)")
    print(f"  Writes:   {len(writes)}  (avg {avg_w:.0f}ms)")
    print(f"  Errors:   {len(errors)}")
    print(f"  Total:    {len(recent)} calls")

    collections = {}
    for e in recent:
        c = e.get("collection", "unknown")
        collections[c] = collections.get(c, 0) + 1
    print(f"  By collection: {collections}")
