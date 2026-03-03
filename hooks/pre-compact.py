#!/usr/bin/env python3
"""
PreCompact Hook — Save working state before context compression

Fires right before Claude Code compresses context. Compaction loses detail,
so we capture what matters:
- What files are being worked on
- Current task/goal (from recent user messages)
- Any decisions or conclusions reached so far

This is a "save game" so post-compaction Claude can pick up where it left off.
"""

import json
import os
import sys
from datetime import datetime
from pathlib import Path
import urllib.request

SMEM_HOME = Path(os.environ.get("SMEM_HOME", Path.home() / ".claude-memory"))
MEMORY_API = os.environ.get("SMEM_URL", "http://localhost:8765")
BRIEF_FILE = SMEM_HOME / "brief.md"
USAGE_LOG = SMEM_HOME / "logs" / "smem_usage.jsonl"
PERSONAL_COLLECTION = os.environ.get("SMEM_PERSONAL", "memory_personal")


def memory_ingest(content: str, collection: str, metadata: dict) -> bool:
    try:
        payload = json.dumps({
            "content": content, "collection": collection, "metadata": metadata
        }).encode()
        req = urllib.request.Request(
            f"{MEMORY_API}/ingest", data=payload,
            headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status == 200
    except Exception as e:
        print(f"[pre-compact] ingest failed: {e}", file=sys.stderr)
        return False


def log_usage(action: str, collection: str, **extra):
    USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "ts": datetime.now().isoformat(),
        "action": action, "collection": collection,
        "latency_ms": 0, "caller": "hook:pre-compact",
        "session": os.environ.get("CLAUDE_SESSION_ID", "unknown")[:8],
        **extra,
    }
    try:
        with open(USAGE_LOG, "a") as f:
            f.write(json.dumps(entry, default=str) + "\n")
    except Exception:
        pass


def parse_transcript(transcript_path: str) -> dict:
    path = Path(transcript_path)
    if not path.exists():
        return {}

    files_modified = []
    recent_assistant_text = []
    recent_user_topics = []

    for line in path.read_text(errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except Exception:
            continue

        role = entry.get("role") or entry.get("type", "")
        msg = entry.get("message", {})

        if role == "user" or msg.get("role") == "user":
            content = msg.get("content") or entry.get("content", "")
            if isinstance(content, str) and len(content.strip()) > 10:
                first_line = content.strip().splitlines()[0][:100]
                if not first_line.startswith(("<", "[", "{")):
                    recent_user_topics.append(first_line)
            elif isinstance(content, list):
                for c in content:
                    if isinstance(c, dict) and c.get("type") == "text":
                        text = c.get("text", "").strip()
                        if text and len(text) > 10:
                            first_line = text.splitlines()[0][:100]
                            if not first_line.startswith(("<", "[", "{")):
                                recent_user_topics.append(first_line)

        if role == "assistant" or msg.get("role") == "assistant":
            content = msg.get("content") or entry.get("content", "")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict):
                        if block.get("type") == "text":
                            text = block.get("text", "").strip()
                            if text and len(text) > 20:
                                recent_assistant_text.append(text[:300])
                                recent_assistant_text = recent_assistant_text[-5:]
                        elif block.get("type") == "tool_use":
                            inp = block.get("input") or {}
                            fp = inp.get("file_path", "")
                            tool = block.get("name", "")
                            if fp and tool in ("Edit", "Write"):
                                files_modified.append(fp)

    return {
        "files_in_flight": list(dict.fromkeys(files_modified))[-10:],
        "current_goal": recent_user_topics[-1] if recent_user_topics else "",
        "recent_topics": list(dict.fromkeys(recent_user_topics))[-5:],
        "assistant_context": recent_assistant_text[-3:],
    }


def main():
    stdin_data = sys.stdin.read()
    transcript_path = None
    session_id = os.environ.get("CLAUDE_SESSION_ID", "unknown")

    try:
        hook_input = json.loads(stdin_data)
        transcript_path = hook_input.get("transcript_path")
    except Exception:
        pass

    if not transcript_path:
        sys.exit(0)

    now = datetime.now()
    timestamp = now.strftime("%Y-%m-%d %H:%M")
    data = parse_transcript(transcript_path)

    lines = [f"# Working State — {timestamp} (session {session_id[:8]})"]
    lines.append("_(pre-compaction snapshot — context about to be compressed)_")

    if data.get("current_goal"):
        lines.append(f"\n## Current Goal\n{data['current_goal']}")

    if data.get("files_in_flight"):
        lines.append("\n## Files In Flight")
        for f in data["files_in_flight"]:
            lines.append(f"- {f}")

    if data.get("assistant_context"):
        lines.append("\n## Recent Context")
        for ctx in data["assistant_context"]:
            lines.append(f"- {ctx[:200]}")

    snapshot = "\n".join(lines)

    if data.get("files_in_flight") or data.get("current_goal"):
        memory_ingest(
            content=snapshot,
            collection=PERSONAL_COLLECTION,
            metadata={
                "type": "working_state",
                "session_id": session_id[:8],
                "date": now.strftime("%Y-%m-%d"),
            }
        )
        log_usage("write", PERSONAL_COLLECTION, content_len=len(snapshot),
                  topic="working_state")

    if data.get("current_goal"):
        BRIEF_FILE.parent.mkdir(parents=True, exist_ok=True)
        brief = BRIEF_FILE.read_text() if BRIEF_FILE.exists() else ""
        note = f"\n[Compaction at {timestamp} — goal: {data['current_goal'][:80]}]"
        if note not in brief:
            BRIEF_FILE.write_text(brief.rstrip() + "\n" + note + "\n")

    sys.exit(0)


if __name__ == "__main__":
    main()
