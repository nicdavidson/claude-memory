"""
Semantic Memory client for Claude Code.

Usage:
    from smem import query, query_all, write, stats

    # Query single collection
    results = query("what happened with the auth bug?")
    results = query("deployment patterns", collection="memory_project", top_k=3)

    # Query across collections (personal + project, merged by relevance)
    results = query_all("deployment patterns")

    # Write to memory
    write("Fixed CORS by adding origin whitelist to middleware",
          topic="bug-fix", tags=["api", "cors"])

    # Check usage stats
    stats()
"""

import json
import os
import time
import requests
from datetime import datetime
from pathlib import Path
from typing import Optional

SMEM_HOME = Path(os.environ.get("SMEM_HOME", Path.home() / ".claude-memory"))
SERVICE_URL = os.environ.get("SMEM_URL", "http://localhost:8765")
USAGE_LOG = SMEM_HOME / "logs" / "smem_usage.jsonl"
USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)

DEFAULT_PERSONAL = os.environ.get("SMEM_PERSONAL", "memory_personal")
DEFAULT_PROJECT = os.environ.get("SMEM_PROJECT", "memory_project")

_CALLER = os.environ.get("SMEM_CALLER", os.environ.get("USER", "unknown"))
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
        print("[smem] Service not reachable at", SERVICE_URL)
        return []
    except Exception as e:
        latency = (time.time() - t0) * 1000
        _log_usage("query", collection, latency, error=str(e),
                   question=question[:200])
        print(f"[smem] Query failed: {e}")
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
        print("[smem] Service not reachable at", SERVICE_URL)
        return None
    except Exception as e:
        latency = (time.time() - t0) * 1000
        _log_usage("write", collection, latency, error=str(e),
                   content_len=len(content))
        print(f"[smem] Write failed: {e}")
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
    """Print usage stats from the log."""
    if not USAGE_LOG.exists():
        print("[smem] No usage log yet.")
        return

    entries = []
    for line in USAGE_LOG.read_text().strip().split("\n"):
        if line:
            try:
                entries.append(json.loads(line))
            except Exception:
                pass

    if not entries:
        print("[smem] No usage entries.")
        return

    cutoff = datetime.now().timestamp() - (days * 86400)
    recent = [e for e in entries
              if datetime.fromisoformat(e["ts"]).timestamp() > cutoff]

    queries = [e for e in recent if e.get("action") in ("query", "query_all")]
    writes = [e for e in recent if e.get("action") == "write"]
    errors = [e for e in recent if "error" in e]

    avg_q = sum(e["latency_ms"] for e in queries) / len(queries) if queries else 0
    avg_w = sum(e["latency_ms"] for e in writes) / len(writes) if writes else 0

    print(f"[smem] Usage stats (last {days} days):")
    print(f"  Queries:  {len(queries)}  (avg {avg_q:.0f}ms)")
    print(f"  Writes:   {len(writes)}  (avg {avg_w:.0f}ms)")
    print(f"  Errors:   {len(errors)}")
    print(f"  Total:    {len(recent)} calls")

    collections = {}
    for e in recent:
        c = e.get("collection", "unknown")
        collections[c] = collections.get(c, 0) + 1
    print(f"  By collection: {collections}")
