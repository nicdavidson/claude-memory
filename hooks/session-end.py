#!/usr/bin/env python3
"""
Recall - SessionEnd / Stop Hook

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

sys.path.insert(0, str(Path(__file__).parent))
from _common import (RECALL_HOME, BRIEF_FILE, PERSONAL, PROJECT,
                      memory_ingest, log_usage, log_hook_event)

DEDUP_FILE = RECALL_HOME / ".session_end_dedup"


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
    lines = [f"# Session Summary - {now} ({session_id[:8]})"]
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
    import time
    t0 = time.time()

    stdin_data = sys.stdin.read()
    transcript_path = None
    session_id = os.environ.get("CLAUDE_SESSION_ID", "unknown")

    try:
        hook_input = json.loads(stdin_data)
        transcript_path = hook_input.get("transcript_path")
    except Exception:
        pass

    if not transcript_path:
        print("[recall:session-end] no transcript path provided", file=sys.stderr)
        sys.exit(0)

    print(f"[recall:session-end] processing transcript: {transcript_path}", file=sys.stderr)
    data = parse_transcript(transcript_path)

    if data["user_message_count"] < 2:
        print(f"[recall:session-end] skipping - only {data['user_message_count']} user turns",
              file=sys.stderr)
        sys.exit(0)

    summary = build_summary(data, session_id)
    summary_hash = content_hash(summary)
    memories_written = 0
    decisions_extracted = 0

    if already_written(summary_hash):
        print("[recall:session-end] summary already written (dedup hit)", file=sys.stderr)
        BRIEF_FILE.parent.mkdir(parents=True, exist_ok=True)
        BRIEF_FILE.write_text(build_brief(data))
        sys.exit(0)

    # 1. Write session summary to personal memory
    if memory_ingest(
        content=summary,
        collection=PERSONAL,
        metadata={
            "type": "session_summary",
            "session_id": session_id[:8],
            "files_count": len(data.get("files_modified", [])),
            "turns": data["user_message_count"],
            "date": datetime.now().strftime("%Y-%m-%d"),
        }
    ):
        memories_written += 1
        print(f"[recall:session-end] wrote session summary to {PERSONAL}", file=sys.stderr)

    log_usage("write", PERSONAL, "hook:session-end",
              content_len=len(summary), topic="session_summary")

    # 2. Write decisions separately (more searchable)
    decisions = extract_decisions(data.get("assistant_text", []))
    if decisions:
        decisions_extracted = len(decisions)
        decision_text = "## Decisions & Lessons\n" + "\n".join(
            f"- {d}" for d in decisions)
        if memory_ingest(
            content=decision_text,
            collection=PERSONAL,
            metadata={
                "type": "decisions",
                "session_id": session_id[:8],
                "date": datetime.now().strftime("%Y-%m-%d"),
            }
        ):
            memories_written += 1
            print(f"[recall:session-end] wrote {len(decisions)} decisions to {PERSONAL}",
                  file=sys.stderr)

        log_usage("write", PERSONAL, "hook:session-end",
                  content_len=len(decision_text), topic="decisions")

    # 3. Significant sessions (5+ files) also go to project memory
    if len(data.get("files_modified", [])) >= 5:
        project_entry = (
            f"Work session {datetime.now().strftime('%Y-%m-%d')}: "
            f"Modified {len(data['files_modified'])} files. "
            f"Topics: {'; '.join(data.get('user_topics', ['unknown'])[:3])}"
        )
        if memory_ingest(
            content=project_entry,
            collection=PROJECT,
            metadata={
                "type": "session_summary",
                "date": datetime.now().strftime("%Y-%m-%d"),
                "files_modified": len(data["files_modified"]),
            }
        ):
            memories_written += 1
            print(f"[recall:session-end] wrote project summary to {PROJECT} "
                  f"({len(data['files_modified'])} files modified)", file=sys.stderr)

        log_usage("write", PROJECT, "hook:session-end",
                  content_len=len(project_entry), topic="session_summary")

    # 4. Update brief for next session
    BRIEF_FILE.parent.mkdir(parents=True, exist_ok=True)
    BRIEF_FILE.write_text(build_brief(data))
    print("[recall:session-end] brief updated for next session", file=sys.stderr)

    mark_written(summary_hash)

    latency = (time.time() - t0) * 1000
    log_hook_event("session_end", latency_ms=latency,
                   files_modified=len(data.get("files_modified", [])),
                   user_turns=data["user_message_count"],
                   memories_written=memories_written,
                   decisions_extracted=decisions_extracted)

    print(f"[recall:session-end] done in {latency:.0f}ms "
          f"({memories_written} memories, {decisions_extracted} decisions)", file=sys.stderr)
    sys.exit(0)


if __name__ == "__main__":
    main()
