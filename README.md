# claude-memory

Persistent semantic memory for Claude Code. Every session starts from where you left off instead of from zero.

## The Problem

Claude Code has no memory between sessions. Every time you start a new session, Claude rediscovers your architecture, re-reads your patterns, and re-learns the decisions you already made. It burns 20-30 tool calls just getting oriented — and you've had this exact conversation three times this week.

## The Fix

A local embedding service + 4 Claude Code hooks that automatically:

1. **Save** what Claude learns at session end (decisions, files modified, lessons)
2. **Load** relevant context at session start (so Claude wakes up with a brief)
3. **Inject** per-prompt memory (you ask about "the auth bug" → Claude already knows you debugged it last Tuesday)
4. **Snapshot** working state before context compression (so compaction doesn't lose your progress)

No cloud dependencies. Your data stays on your machine. Works on CPU — no GPU required.

## Quick Start

```bash
git clone https://github.com/YOUR_USERNAME/claude-memory.git
cd claude-memory
./install.sh
```

That's it. Open a new Claude Code session and the hooks fire automatically.

The installer:
- Creates `~/.claude-memory/` for data storage
- Sets up a Python venv and installs dependencies
- Copies hooks to `~/.claude/hooks/`
- Registers hooks in `~/.claude/settings.json` (backs up existing first)
- Starts the embedding server
- Runs a smoke test

### First run takes ~2 minutes

The embedding model (~1.3GB) downloads on first launch. Subsequent starts take ~5 seconds on GPU, ~15 seconds on CPU.

## How It Works

```
┌─────────────────────────────────────────────────────┐
│                    Claude Code                       │
│                                                      │
│  SessionStart ──→ hooks/session-start.py            │
│    "Here's what you were working on last time"       │
│                                                      │
│  UserPrompt ──→ hooks/user-prompt.py                │
│    "Here's relevant context for this question"       │
│                                                      │
│  PreCompact ──→ hooks/pre-compact.py                │
│    "Saving working state before context shrinks"     │
│                                                      │
│  SessionEnd ──→ hooks/session-end.py                │
│    "Extracting decisions and lessons from session"   │
│                                                      │
└──────────────────────┬──────────────────────────────┘
                       │ HTTP (localhost:8765)
                       ▼
              ┌─────────────────┐
              │  Memory Server  │
              │  FastAPI +      │
              │  ChromaDB +     │
              │  BGE-large      │
              └─────────────────┘
              Storage: ~/.claude-memory/chromadb/
```

**Four hooks, one server, zero configuration required.**

## GPU vs CPU

| Setup | Query Latency | Notes |
|-------|--------------|-------|
| NVIDIA GPU (any) | ~7ms | Best experience. Any gaming GPU from the last 6 years works. |
| CPU only | ~130ms | Totally fine. You won't notice 130ms per prompt. |
| Apple Silicon | ~50ms | MPS backend, works great on M1/M2/M3. |

The per-prompt hook blocks each interaction by the query latency. At 130ms on CPU, that's imperceptible. The session-start and session-end hooks aren't latency-sensitive at all.

**Bottom line: no GPU needed.** The server auto-detects and falls back to CPU.

## What Gets Stored

### Automatic (via hooks)

- **Session summaries** — topics discussed, files modified, tools used
- **Decisions & lessons** — sentences containing "fixed by", "the issue was", "decided to", "because", etc. are automatically extracted
- **Working state snapshots** — captured before context compression so nothing is lost
- **Session briefs** — a one-liner about what you were doing, loaded next session

### Manual (via client)

Write specific lessons after solving hard problems:

```python
# In your CLAUDE.md or from Claude Code directly
import sys; sys.path.insert(0, '/path/to/claude-memory/client')
from smem import query, write

# Write a lesson
write("CORS issue fixed by adding origin whitelist to FastAPI middleware. "
      "The default CORSMiddleware allows all origins in dev but blocks in prod.",
      topic="bug-fix", tags=["fastapi", "cors"])

# Query memory
results = query("CORS middleware configuration")
for r in results:
    print(f"[{r['distance']:.2f}] {r['content'][:100]}")
```

**Manual writes are worth 10x automated summaries.** The automated hooks capture "what happened" — your manual writes capture "what I learned."

## Configuration

All configuration is via environment variables. Set them in your shell profile or before starting the server.

| Variable | Default | Description |
|----------|---------|-------------|
| `SMEM_HOME` | `~/.claude-memory` | Data directory (chromadb, logs, briefs) |
| `SMEM_PORT` | `8765` | Server port |
| `SMEM_URL` | `http://localhost:8765` | Server URL (for hooks/client) |
| `SMEM_DEVICE` | `auto` | `auto`, `cpu`, `cuda`, `cuda:0`, `cuda:1` |
| `SMEM_MODEL` | `BAAI/bge-large-en-v1.5` | Embedding model (any sentence-transformers model) |
| `SMEM_PERSONAL` | `memory_personal` | Personal memory collection name |
| `SMEM_PROJECT` | `memory_project` | Project-wide memory collection name |
| `SMEM_COLLECTIONS` | `memory_personal,memory_project` | Collections queried by user-prompt hook |
| `SMEM_DISTANCE_THRESHOLD` | `0.60` | Relevance gate (lower = stricter, 0.60 recommended) |
| `SMEM_PROTECTED` | `memory_personal,memory_project` | Collections that require `?confirm=NUKE` to delete |

## API Reference

The server exposes a simple REST API:

```bash
# Health check
curl http://localhost:8765/health

# Write a document
curl -X POST http://localhost:8765/ingest \
  -H "Content-Type: application/json" \
  -d '{"content": "your text here", "collection": "memory_personal", "metadata": {"topic": "example"}}'

# Query
curl -X POST http://localhost:8765/query \
  -H "Content-Type: application/json" \
  -d '{"query": "your search", "collection": "memory_personal", "top_k": 5}'

# List collections
curl http://localhost:8765/collections

# Usage stats
curl http://localhost:8765/stats
```

## Manual Setup

If you don't want to run `install.sh`:

### 1. Install the server

```bash
cd server
python3 -m venv ~/.claude-memory/venv
~/.claude-memory/venv/bin/pip install -r requirements.txt

# Start it
SMEM_HOME=~/.claude-memory ~/.claude-memory/venv/bin/python3 service.py
```

### 2. Install the hooks

```bash
mkdir -p ~/.claude/hooks
cp hooks/*.py ~/.claude/hooks/
# Rename to avoid conflicts with other hooks
for f in ~/.claude/hooks/session-start.py ~/.claude/hooks/session-end.py \
         ~/.claude/hooks/user-prompt.py ~/.claude/hooks/pre-compact.py; do
    mv "$f" "${f%.py}" && mv "${f%.py}" "$(dirname $f)/smem-$(basename $f).py" 2>/dev/null || true
done
```

### 3. Register hooks

Add to `~/.claude/settings.json`:

```json
{
  "hooks": {
    "SessionStart": [
      {"matcher": "*", "hooks": [{"type": "command", "command": "python3 ~/.claude/hooks/smem-session-start.py"}]}
    ],
    "UserPromptSubmit": [
      {"hooks": [{"type": "command", "command": "python3 ~/.claude/hooks/smem-user-prompt.py"}]}
    ],
    "PreCompact": [
      {"matcher": "*", "hooks": [{"type": "command", "command": "python3 ~/.claude/hooks/smem-pre-compact.py"}]}
    ],
    "Stop": [
      {"matcher": "*", "hooks": [{"type": "command", "command": "python3 ~/.claude/hooks/smem-session-end.py"}]}
    ]
  }
}
```

## Writing Good Memories

The automated hooks will capture session summaries. That's fine for "what happened Tuesday." But the real value comes from specific, searchable lessons:

**Good writes** (specific, searchable):
- "FastAPI CORS: use `allow_origins=['http://localhost:3000']` not `['*']` in production"
- "PostgreSQL connection pool exhaustion fixed by setting `max_overflow=10` in SQLAlchemy"
- "The auth flow uses JWT with 15min access tokens and 7-day refresh tokens stored in httpOnly cookies"

**Less useful writes** (vague, matches everything):
- "Worked on the API today"
- "Fixed some bugs"
- "Modified 3 files"

**When to write:**
- After debugging something for more than 5 minutes
- After making a non-obvious architectural decision
- When you discover a gotcha that'll bite you again
- When you choose one approach over another (and why)

## Managing the Server

```bash
# Start
SMEM_HOME=~/.claude-memory ~/.claude-memory/venv/bin/python3 server/service.py &

# Stop
kill $(cat ~/.claude-memory/server.pid)

# Check status
curl http://localhost:8765/health

# View logs
tail -f ~/.claude-memory/logs/server.log

# Usage stats
curl http://localhost:8765/stats

# Run as systemd service (Linux)
# Copy the example unit file and adjust paths:
#   sudo cp claude-memory.service /etc/systemd/system/
#   sudo systemctl enable --now claude-memory
```

## How Much Space Does It Use?

- **Embedding model**: ~1.3 GB (downloaded once, cached by sentence-transformers)
- **ChromaDB**: ~1 MB per 100 documents (grows slowly)
- **Logs**: ~1 KB per session (auto-rotates)

After months of heavy use, expect ~200MB of ChromaDB data. Negligible.

## Troubleshooting

**Server won't start**: Check `~/.claude-memory/logs/server.log`. Most common issue: port 8765 already in use. Set `SMEM_PORT` to something else.

**Hooks not firing**: Verify `~/.claude/settings.json` has the hook entries. Run `python3 ~/.claude/hooks/smem-session-start.py` manually to test.

**No results from queries**: The collections might be empty. Write some initial context manually, or wait for a few sessions to build up memory.

**Slow on CPU**: Expected ~130ms per query. If significantly slower, check that no other process is saturating CPU during Claude Code sessions.

## License

MIT
