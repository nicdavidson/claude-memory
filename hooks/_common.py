"""Shared utilities for Recall hooks."""

import json
import os
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
import urllib.request

RECALL_HOME = Path(os.environ.get("RECALL_HOME", Path.home() / ".recall"))
RECALL_URL = os.environ.get("RECALL_URL", "http://localhost:8765")
BRIEF_FILE = RECALL_HOME / "brief.md"
USAGE_LOG = RECALL_HOME / "logs" / "usage.jsonl"
DB_PATH = RECALL_HOME / "recall.db"

PERSONAL = os.environ.get("RECALL_PERSONAL", "memory_personal")
PROJECT = os.environ.get("RECALL_PROJECT", "memory_project")
COLLECTIONS = os.environ.get("RECALL_COLLECTIONS", f"{PERSONAL},{PROJECT}").split(",")
DISTANCE_THRESHOLD = float(os.environ.get("RECALL_DISTANCE_THRESHOLD", "0.60"))


def memory_query(query: str, collection: str, top_k: int = 3) -> list:
    try:
        payload = json.dumps({
            "query": query, "collection": collection, "top_k": top_k
        }).encode()
        req = urllib.request.Request(
            f"{RECALL_URL}/query", data=payload,
            headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            return json.loads(resp.read()).get("results", [])
    except Exception:
        return []


def memory_ingest(content: str, collection: str, metadata: dict) -> bool:
    try:
        payload = json.dumps({
            "content": content, "collection": collection, "metadata": metadata
        }).encode()
        req = urllib.request.Request(
            f"{RECALL_URL}/ingest", data=payload,
            headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status == 200
    except Exception as e:
        print(f"[recall] ingest failed: {e}", file=sys.stderr)
        return False


def log_usage(action: str, collection: str, caller: str, **extra):
    USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "ts": datetime.now().isoformat(),
        "action": action, "collection": collection,
        "latency_ms": extra.pop("latency_ms", 0),
        "caller": caller,
        "session": os.environ.get("CLAUDE_SESSION_ID", "unknown")[:8],
        **extra,
    }
    try:
        with open(USAGE_LOG, "a") as f:
            f.write(json.dumps(entry, default=str) + "\n")
    except Exception:
        pass


def log_hook_event(hook_type: str, **extra):
    """Write a hook lifecycle event to the SQLite reporting DB."""
    if not DB_PATH.exists():
        return
    try:
        conn = sqlite3.connect(str(DB_PATH))
        conn.execute(
            """INSERT INTO hook_events (ts, hook_type, session_id,
               files_modified, user_turns, memories_written, decisions_extracted, latency_ms)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (datetime.now().isoformat(), hook_type,
             os.environ.get("CLAUDE_SESSION_ID", "unknown")[:8],
             extra.get("files_modified", 0),
             extra.get("user_turns", 0),
             extra.get("memories_written", 0),
             extra.get("decisions_extracted", 0),
             extra.get("latency_ms", 0))
        )
        conn.commit()
        conn.close()
    except Exception:
        pass
