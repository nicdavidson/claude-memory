#!/usr/bin/env python3
"""
SessionStart Hook — Context priming from semantic memory

Fires when a new Claude Code session starts.
Queries semantic memory for relevant context based on the current project,
so the session starts warm with prior knowledge instead of from zero.
"""

import json
import os
import sys
from pathlib import Path
import urllib.request

SMEM_HOME = Path(os.environ.get("SMEM_HOME", Path.home() / ".claude-memory"))
MEMORY_API = os.environ.get("SMEM_URL", "http://localhost:8765")
BRIEF_FILE = SMEM_HOME / "brief.md"
USAGE_LOG = SMEM_HOME / "logs" / "smem_usage.jsonl"


def memory_query(query: str, collection: str, top_k: int = 3) -> list:
    try:
        payload = json.dumps({
            "query": query, "collection": collection, "top_k": top_k
        }).encode()
        req = urllib.request.Request(
            f"{MEMORY_API}/query", data=payload,
            headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            return json.loads(resp.read()).get("results", [])
    except Exception:
        return []


def log_usage(action: str, collection: str, **extra):
    USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "ts": __import__("datetime").datetime.now().isoformat(),
        "action": action, "collection": collection,
        "latency_ms": 0, "caller": "hook:session-start",
        "session": "startup", **extra,
    }
    try:
        with open(USAGE_LOG, "a") as f:
            f.write(json.dumps(entry, default=str) + "\n")
    except Exception:
        pass


def main():
    parts = []
    cwd = os.environ.get("PWD", os.getcwd())

    # 1. Brief from last session
    if BRIEF_FILE.exists():
        brief = BRIEF_FILE.read_text().strip()
        if brief and "CURRENT MISSION" in brief:
            parts.append(f"## Last Session Brief\n{brief}")

    # 2. Project-relevant memory
    cwd_name = Path(cwd).name
    project_query = f"working on {cwd_name} project files decisions"

    for collection in ["memory_personal", "memory_project"]:
        results = memory_query(project_query, collection, top_k=3)
        if results:
            snippets = []
            for r in results:
                content = r.get("content", "").strip()
                dist = r.get("distance", 1.0)
                if content and dist < 0.8 and len(content) > 30:
                    snippets.append(content[:300])
            if snippets:
                parts.append(f"## Recent Memory ({collection})\n" +
                             "\n\n".join(snippets))
                log_usage("query", collection, question=project_query,
                          result_count=len(snippets))

    if parts:
        output = "\n\n---\n\n".join(parts)
        print(output)
    else:
        print("[session-start] no prior context found", file=sys.stderr)

    sys.exit(0)


if __name__ == "__main__":
    main()
