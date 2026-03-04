#!/usr/bin/env python3
"""
Recall - SessionStart Hook

Fires when a new Claude Code session starts.
Queries semantic memory for relevant context based on the current project,
so the session starts warm with prior knowledge instead of from zero.
"""

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _common import (RECALL_HOME, BRIEF_FILE, PERSONAL, PROJECT,
                      memory_query, log_usage, log_hook_event)


def main():
    t0 = time.time()
    parts = []
    cwd = os.environ.get("PWD", os.getcwd())
    queries_made = 0

    # 1. Brief from last session
    if BRIEF_FILE.exists():
        brief = BRIEF_FILE.read_text().strip()
        if brief and "CURRENT MISSION" in brief:
            parts.append(f"## Last Session Brief\n{brief}")
            print("[recall:session-start] loaded brief from last session", file=sys.stderr)

    # 2. Project-relevant memory
    cwd_name = Path(cwd).name
    project_query = f"working on {cwd_name} project files decisions"

    for collection in [PERSONAL, PROJECT]:
        results = memory_query(project_query, collection, top_k=3)
        queries_made += 1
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
                log_usage("query", collection, "hook:session-start",
                          question=project_query, result_count=len(snippets))
                print(f"[recall:session-start] loaded {len(snippets)} memories from {collection}",
                      file=sys.stderr)

    latency = (time.time() - t0) * 1000
    log_hook_event("session_start", latency_ms=latency)

    if parts:
        output = "\n\n---\n\n".join(parts)
        print(output)
    else:
        print("[recall:session-start] no prior context found", file=sys.stderr)

    sys.exit(0)


if __name__ == "__main__":
    main()
