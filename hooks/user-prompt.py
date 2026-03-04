#!/usr/bin/env python3
"""
Recall - UserPromptSubmit Hook

Fires before Claude processes each user prompt. Queries semantic memory
with the user's prompt text and returns relevant context as additionalContext.

Design constraints:
  - Must be FAST (<4s) - blocks every single prompt
  - Skip trivial/short prompts that won't benefit from context
  - Use distance threshold to avoid injecting noise
"""

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _common import (COLLECTIONS, DISTANCE_THRESHOLD,
                      memory_query, log_usage, log_hook_event)

MIN_PROMPT_LENGTH = 15

SKIP_PATTERNS = {
    "continue", "continue.", "yes", "no", "ok", "okay", "y", "n",
    "go ahead", "do it", "proceed", "looks good", "lgtm", "ship it",
    "run it", "try again", "retry",
}


def format_results(results: list, max_chars: int = 1200) -> str:
    snippets = []
    total = 0
    for r in results:
        content = r.get("content", "").strip()
        dist = r.get("distance", 1.0)
        col = r.get("collection", "")
        if content and dist < DISTANCE_THRESHOLD and len(content) > 30:
            snippet = content[:400]
            if total + len(snippet) > max_chars:
                break
            col_tag = f" [{col}]" if col else ""
            snippets.append(f"- {snippet}{col_tag}")
            total += len(snippet)
    return "\n\n".join(snippets)


def main():
    try:
        hook_input = json.load(sys.stdin)
    except Exception:
        sys.exit(0)

    prompt = hook_input.get("prompt", "").strip()

    if len(prompt) < MIN_PROMPT_LENGTH:
        sys.exit(0)
    if prompt.lower().rstrip(".!") in SKIP_PATTERNS:
        sys.exit(0)
    if prompt.startswith("!") or prompt.startswith("/"):
        sys.exit(0)

    t0 = time.time()

    query_text = prompt[:300]
    all_results = []

    for col in COLLECTIONS:
        col = col.strip()
        results = memory_query(query_text, col, top_k=3)
        for r in results:
            r["collection"] = col
            all_results.append(r)

    all_results.sort(key=lambda x: x.get("distance", 999))
    top = all_results[:5]

    latency = (time.time() - t0) * 1000
    context = format_results(top)

    if context:
        log_usage("query_all", ",".join(COLLECTIONS), "hook:user-prompt",
                  latency_ms=latency, question=query_text[:200],
                  result_count=len(top),
                  top_distance=top[0]["distance"] if top else None)
        log_hook_event("user_prompt", latency_ms=latency)

        output = {
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": f"## Semantic Memory (relevant context)\n{context}",
            }
        }
        json.dump(output, sys.stdout)
    else:
        log_usage("query_all", ",".join(COLLECTIONS), "hook:user-prompt",
                  latency_ms=latency, question=query_text[:200],
                  result_count=0, skipped="no_relevant_results")

    sys.exit(0)


if __name__ == "__main__":
    main()
