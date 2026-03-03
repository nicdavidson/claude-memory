#!/usr/bin/env python3
"""
SessionEnd / Stop Hook — Structured memory persistence

Fires when a Claude Code session ends. Extracts structured information
from the session transcript and writes useful summaries to memory.

What it captures:
- Files modified and why
- Decisions made (keywords: "fixed", "decided", "because", "the issue was")
- User topics (what was asked about)
- Brief update for next session continuity
"""

import hashlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path
import urllib.request

SMEM_HOME = Path(os.environ.get("SMEM_HOME", Path.home() / ".claude-memory"))
MEMORY_API = os.environ.get("SMEM_URL", "http://localhost:8765")
BRIEF_FILE = SMEM_HOME / "brief.md"
DEDUP_FILE = SMEM_HOME / ".session_end_dedup"
USAGE_LOG = SMEM_HOME / "logs" / "smem_usage.jsonl"

# Which collection gets personal session summaries
PERSONAL_COLLECTION = os.environ.get("SMEM_PERSONAL", "memory_personal")
# Which collection gets project-wide summaries (for significant sessions)
PROJECT_COLLECTION = os.environ.get("SMEM_PROJECT", "memory_project")


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def already_written(summary_hash: str) -> bool:
    if not DEDUP_FILE.exists():
        return False
    try:
        state = json.loads(DEDUP_FILE.read_text())
        if state.get("date") != datetime.now().strftime("%Y-%m-%d"):
            return False
        return summary_hash in state.get("hashes", [])
    except Exception:
        return False


def mark_written(summary_hash: str):
    state = {"date": datetime.now().strftime("%Y-%m-%d"), "hashes": []}
    if DEDUP_FILE.exists():
        try:
            state = json.loads(DEDUP_FILE.read_text())
            if state.get("date") != datetime.now().strftime("%Y-%m-%d"):
                state = {"date": datetime.now().strftime("%Y-%m-%d"), "hashes": []}
        except Exception:
            pass
    state["hashes"].append(summary_hash)
    state["hashes"] = state["hashes"][-20:]
    DEDUP_FILE.write_text(json.dumps(state))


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
        print(f"[session-end] ingest failed: {e}", file=sys.stderr)
        return False


def log_usage(action: str, collection: str, **extra):
    USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "ts": datetime.now().isoformat(),
        "action": action, "collection": collection,
        "latency_ms": 0, "caller": "hook:session-end",
        "session": os.environ.get("CLAUDE_SESSION_ID", "unknown")[:8],
        **extra,
    }
    try:
        with open(USAGE_LOG, "a") as f:
            f.write(json.dumps(entry, default=str) + "\n")
    except Exception:
        pass


def parse_transcript(transcript_path: str) -> dict:
    """Extract structured info from the JSONL transcript."""
    path = Path(transcript_path)
    if not path.exists():
        return {}

    files_modified = []
    tools_used = {}
    assistant_text_blocks = []
    user_message_count = 0
    user_topics = []

    for line in path.read_text(errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue

        role = entry.get("role") or entry.get("type", "")
        msg = entry.get("message", {})

        if role == "user" or msg.get("role") == "user":
            user_message_count += 1
            content = msg.get("content") or entry.get("content", "")
            if isinstance(content, str) and len(content.strip()) > 10:
                first_line = content.strip().splitlines()[0][:100]
                if not first_line.startswith(("<", "[", "{")):
                    user_topics.append(first_line)
            elif isinstance(content, list):
                for c in content:
                    if isinstance(c, dict) and c.get("type") == "text":
                        text = c.get("text", "").strip()
                        if text and len(text) > 10:
                            first_line = text.splitlines()[0][:100]
                            if not first_line.startswith(("<", "[", "{")):
                                user_topics.append(first_line)

        if role == "assistant" or msg.get("role") == "assistant":
            content = msg.get("content") or entry.get("content", "")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict):
                        if block.get("type") == "text":
                            text = block.get("text", "").strip()
                            if text:
                                assistant_text_blocks.append(text)
                        elif block.get("type") == "tool_use":
                            tool = block.get("name", "")
                            if tool:
                                tools_used[tool] = tools_used.get(tool, 0) + 1
                            inp = block.get("input") or {}
                            fp = inp.get("file_path", "")
                            if fp and tool in ("Edit", "Write"):
                                files_modified.append(fp)
            elif isinstance(content, str) and content.strip():
                assistant_text_blocks.append(content.strip())

    return {
        "user_message_count": user_message_count,
        "user_topics": list(dict.fromkeys(user_topics))[-10:],
        "files_modified": list(dict.fromkeys(files_modified)),
        "tools_used": tools_used,
        "assistant_text": assistant_text_blocks,
    }


def extract_decisions(assistant_blocks: list[str]) -> list[str]:
    """Pull out sentences that sound like decisions or lessons."""
    keywords = [
        "the issue was", "fixed by", "the problem",
        "decided to", "chose", "because",
        "lesson", "learned", "turns out",
        "the fix", "root cause", "resolved",
        "changed to", "switched from", "instead of",
    ]
    findings = []
    for block in assistant_blocks:
        for sentence in block.replace("\n", " ").split(". "):
            sentence_lower = sentence.lower().strip()
            if any(kw in sentence_lower for kw in keywords) and len(sentence) > 30:
                findings.append(sentence.strip()[:200])
    return list(dict.fromkeys(findings))[:8]


def build_summary(data: dict, session_id: str) -> str:
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = [f"# Session Summary — {now} ({session_id[:8]})"]
    lines.append(f"Turns: {data['user_message_count']}")

    if data.get("user_topics"):
        lines.append("\n## Topics")
        for t in data["user_topics"][:5]:
            lines.append(f"- {t}")

    if data.get("files_modified"):
        lines.append(f"\n## Files Modified ({len(data['files_modified'])})")
        for f in data["files_modified"][:15]:
            lines.append(f"- {f}")

    if data.get("tools_used"):
        tool_summary = ", ".join(f"{k}:{v}" for k, v in sorted(
            data["tools_used"].items(), key=lambda x: -x[1])[:6])
        lines.append(f"\n## Tools: {tool_summary}")

    decisions = extract_decisions(data.get("assistant_text", []))
    if decisions:
        lines.append("\n## Decisions & Lessons")
        for d in decisions:
            lines.append(f"- {d}")

    return "\n".join(lines)


def build_brief(data: dict) -> str:
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    mission = data["user_topics"][-1][:120] if data.get("user_topics") else "Ongoing work"
    context_parts = []
    if data.get("files_modified"):
        context_parts.append(
            f"Files: {', '.join(Path(f).name for f in data['files_modified'][-5:])}")
    if data.get("user_topics") and len(data["user_topics"]) > 1:
        context_parts.append(f"Also discussed: {'; '.join(data['user_topics'][-3:-1])}")

    return f"""CURRENT MISSION: {mission}
LAST ACTIVE: {now}
PENDING TASKS: none
CONTEXT: {' | '.join(context_parts) if context_parts else 'No additional context'}
"""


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

    data = parse_transcript(transcript_path)
    if data["user_message_count"] < 2:
        sys.exit(0)

    summary = build_summary(data, session_id)
    summary_hash = content_hash(summary)

    if already_written(summary_hash):
        BRIEF_FILE.parent.mkdir(parents=True, exist_ok=True)
        BRIEF_FILE.write_text(build_brief(data))
        sys.exit(0)

    # 1. Write session summary to personal memory
    memory_ingest(
        content=summary,
        collection=PERSONAL_COLLECTION,
        metadata={
            "type": "session_summary",
            "session_id": session_id[:8],
            "files_count": len(data.get("files_modified", [])),
            "turns": data["user_message_count"],
            "date": datetime.now().strftime("%Y-%m-%d"),
        }
    )
    log_usage("write", PERSONAL_COLLECTION, content_len=len(summary),
              topic="session_summary")

    # 2. Write decisions separately (more searchable)
    decisions = extract_decisions(data.get("assistant_text", []))
    if decisions:
        decision_text = "## Decisions & Lessons\n" + "\n".join(
            f"- {d}" for d in decisions)
        memory_ingest(
            content=decision_text,
            collection=PERSONAL_COLLECTION,
            metadata={
                "type": "decisions",
                "session_id": session_id[:8],
                "date": datetime.now().strftime("%Y-%m-%d"),
            }
        )
        log_usage("write", PERSONAL_COLLECTION, content_len=len(decision_text),
                  topic="decisions")

    # 3. Significant sessions (5+ files) also go to project memory
    if len(data.get("files_modified", [])) >= 5:
        project_entry = (
            f"Work session {datetime.now().strftime('%Y-%m-%d')}: "
            f"Modified {len(data['files_modified'])} files. "
            f"Topics: {'; '.join(data.get('user_topics', ['unknown'])[:3])}"
        )
        memory_ingest(
            content=project_entry,
            collection=PROJECT_COLLECTION,
            metadata={
                "type": "session_summary",
                "date": datetime.now().strftime("%Y-%m-%d"),
                "files_modified": len(data["files_modified"]),
            }
        )
        log_usage("write", PROJECT_COLLECTION, content_len=len(project_entry),
                  topic="session_summary")

    # 4. Update brief for next session
    BRIEF_FILE.parent.mkdir(parents=True, exist_ok=True)
    BRIEF_FILE.write_text(build_brief(data))

    mark_written(summary_hash)
    sys.exit(0)


if __name__ == "__main__":
    main()
