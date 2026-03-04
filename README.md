# Recall

Persistent semantic memory for Claude Code. Every session starts from where you left off instead of from zero.

## The Problem

Claude Code has no memory between sessions. Every time you start a new session, Claude rediscovers your architecture, re-reads your patterns, and re-learns the decisions you already made. It burns 20-30 tool calls just getting oriented - and you've had this exact conversation three times this week.

## The Fix

A local embedding service + 4 Claude Code hooks that automatically:

1. **Save** what Claude learns at session end (decisions, files modified, lessons)
2. **Load** relevant context at session start (so Claude wakes up with a brief)
3. **Inject** per-prompt memory (you ask about "the auth bug" - Claude already knows you debugged it last Tuesday)
4. **Snapshot** working state before context compression (so compaction doesn't lose your progress)

No cloud dependencies. Your data stays on your machine. Works on CPU - no GPU required.

## Quick Start

```bash
git clone https://github.com/nicdavidson/recall.git
cd recall
./install.sh
```

That's it. Open a new Claude Code session and the hooks fire automatically.

The installer:
- Creates `~/.recall/` with server, hooks, client, and tools
- Sets up a Python venv and installs dependencies
- Initializes a SQLite reporting database
- Registers hooks in `~/.claude/settings.json` (backs up existing config first)
- Starts the embedding server
- Runs a smoke test

### First run takes ~2 minutes

The embedding model (~1.3GB) downloads on first launch. Subsequent starts take ~5 seconds on GPU, ~15 seconds on CPU.

## How It Works

```
┌─────────────────────────────────────────────────────┐
│                    Claude Code                       │
│                                                      │
│  SessionStart --> hooks/session-start.py             │
│    "Here's what you were working on last time"       │
│                                                      │
│  UserPrompt --> hooks/user-prompt.py                 │
│    "Here's relevant context for this question"       │
│                                                      │
│  PreCompact --> hooks/pre-compact.py                 │
│    "Saving working state before context shrinks"     │
│                                                      │
│  SessionEnd --> hooks/session-end.py                 │
│    "Extracting decisions and lessons from session"   │
│                                                      │
└──────────────────────┬──────────────────────────────┘
                       | HTTP (localhost:8765)
                       v
              ┌─────────────────┐
              │  Recall Server  │
              │  FastAPI +      │
              │  ChromaDB +     │
              │  BGE-large      │
              │  + SQLite       │
              └─────────────────┘
              Storage: ~/.recall/
```

**Four hooks, one server, zero configuration required.**

## GPU vs CPU

| Setup | Query Latency | Notes |
|-------|--------------|-------|
| NVIDIA GPU (any) | ~7ms | Best experience. Any gaming GPU from the last 6 years works. |
| CPU only | ~130ms | Totally fine. You won't notice 130ms per prompt. |

The per-prompt hook blocks each interaction by the query latency. At 130ms on CPU, that's imperceptible. The session-start and session-end hooks aren't latency-sensitive at all.

**Bottom line: no GPU needed.** The server auto-detects and falls back to CPU.

## What Gets Stored

### Automatic (via hooks)

- **Session summaries** - topics discussed, files modified, tools used
- **Decisions & lessons** - sentences containing "fixed by", "the issue was", "decided to", etc. are automatically extracted
- **Working state snapshots** - captured before context compression so nothing is lost
- **Session briefs** - a short summary of what you were doing, loaded at next session start

### Manual (via client)

Write specific lessons after solving hard problems:

```python
from client.recall import query, write

# Write a lesson
write("CORS issue fixed by adding origin whitelist to FastAPI middleware. "
      "The default CORSMiddleware allows all origins in dev but blocks in prod.",
      topic="bug-fix", tags=["fastapi", "cors"])

# Query memory
results = query("CORS middleware configuration")
for r in results:
    print(f"[{r['distance']:.2f}] {r['content'][:100]}")
```

**Manual writes are worth 10x automated summaries.** The automated hooks capture "what happened" - your manual writes capture "what I learned."

## Reporting

Recall tracks everything in a SQLite database for querying and analysis:

```bash
# View collection stats, reporting DB info, log sizes
python3 ~/.recall/tools/cleanup.py stats

# Hit the reporting API
curl http://localhost:8765/reporting
```

The `/reporting` endpoint returns:
- **by_action** - ingests vs queries breakdown
- **by_collection** - which collections get the most use
- **by_caller** - hooks vs manual client usage
- **hooks** - lifecycle events (which hooks fire, how often, latency)
- **daily_trend** - operations per day over time
- **collection_sizes** - document counts at last startup

## Document Ingestion

Bulk-load documentation, notes, or any text corpus:

```bash
# Ingest all markdown files from a docs directory
python3 ~/.recall/tools/ingest-docs.py ./docs/ --collection my_docs

# Custom glob pattern and chunk size
python3 ~/.recall/tools/ingest-docs.py ./src/ -c codebase -p "**/*.py" --chunk-size 800

# Dry run - preview what would be ingested
python3 ~/.recall/tools/ingest-docs.py ./docs/ -c test --dry-run

# Add metadata tags
python3 ~/.recall/tools/ingest-docs.py ./api/ -c docs -t api -t v2
```

Files are automatically chunked at paragraph boundaries with configurable overlap for better retrieval.

## Maintenance

```bash
# Show all collection sizes and DB stats
python3 ~/.recall/tools/cleanup.py stats

# Find duplicates (dry run first)
python3 ~/.recall/tools/cleanup.py dedup memory_personal --dry-run
python3 ~/.recall/tools/cleanup.py dedup memory_personal

# Prune old entries (default: older than 90 days)
python3 ~/.recall/tools/cleanup.py prune memory_personal --older-than 90 --dry-run
python3 ~/.recall/tools/cleanup.py prune memory_personal --older-than 90

# Compact the reporting database
python3 ~/.recall/tools/cleanup.py vacuum
```

## Configuration

All configuration via environment variables. Set in your shell profile, `.env` file, or `/etc/recall/recall.env` for systemd.

| Variable | Default | Description |
|----------|---------|-------------|
| `RECALL_HOME` | `~/.recall` | Data directory (chromadb, logs, DB) |
| `RECALL_PORT` | `8765` | Server port |
| `RECALL_URL` | `http://localhost:8765` | Server URL (for hooks/client) |
| `RECALL_DEVICE` | `auto` | `auto`, `cpu`, `cuda`, `cuda:0`, `cuda:1` |
| `RECALL_MODEL` | `BAAI/bge-large-en-v1.5` | Embedding model |
| `RECALL_PERSONAL` | `memory_personal` | Personal memory collection name |
| `RECALL_PROJECT` | `memory_project` | Project-wide memory collection name |
| `RECALL_COLLECTIONS` | `memory_personal,memory_project` | Collections queried per-prompt |
| `RECALL_DISTANCE_THRESHOLD` | `0.60` | Relevance gate (lower = stricter) |
| `RECALL_LOG_LEVEL` | `INFO` | Logging verbosity |

## API Reference

```bash
# Health check
curl http://localhost:8765/health

# Ingest a document
curl -X POST http://localhost:8765/ingest \
  -H "Content-Type: application/json" \
  -d '{"content": "your text", "collection": "memory_personal", "metadata": {"topic": "example"}}'

# Semantic search
curl -X POST http://localhost:8765/query \
  -H "Content-Type: application/json" \
  -d '{"query": "your search", "collection": "memory_personal", "top_k": 5}'

# List collections with doc counts
curl http://localhost:8765/collections

# Reporting dashboard
curl http://localhost:8765/reporting

# Legacy stats (from JSONL log)
curl http://localhost:8765/stats

# Delete a collection
curl -X DELETE http://localhost:8765/collection/my_collection

# Delete a specific document
curl -X DELETE http://localhost:8765/collection/my_collection/document/doc_id_here
```

## Running as a Service

### systemd (Linux)

```bash
# Edit recall.service and adjust paths/user as needed
sudo cp recall.service /etc/systemd/system/recall@.service
sudo systemctl enable --now recall@$USER
```

### Manual

```bash
# Start
RECALL_HOME=~/.recall ~/.recall/venv/bin/uvicorn \
  --app-dir ~/.recall/server service:app --host 0.0.0.0 --port 8765 &

# Stop
kill $(cat ~/.recall/server.pid)

# Status
curl http://localhost:8765/health

# Logs
tail -f ~/.recall/logs/server.log
```

## Writing Good Memories

The automated hooks capture session summaries. That's fine for "what happened Tuesday." But the real value comes from specific, searchable lessons:

**Good writes** (specific, searchable):
- "FastAPI CORS: use `allow_origins=['http://localhost:3000']` not `['*']` in production"
- "PostgreSQL connection pool exhaustion fixed by setting `max_overflow=10` in SQLAlchemy"
- "The auth flow uses JWT with 15min access tokens and 7-day refresh tokens in httpOnly cookies"

**Less useful writes** (vague, matches everything):
- "Worked on the API today"
- "Fixed some bugs"

**When to write:**
- After debugging something for more than 5 minutes
- After making a non-obvious architectural decision
- When you discover a gotcha that'll bite you again
- When you choose one approach over another (and why)

## How Much Space Does It Use?

- **Embedding model**: ~1.3 GB (downloaded once, cached by sentence-transformers)
- **ChromaDB**: ~1 MB per 100 documents
- **SQLite DB**: ~100 KB per 1000 operations
- **Logs**: ~1 KB per session

After months of heavy use, expect ~200MB of ChromaDB data. Negligible.

## Troubleshooting

**Server won't start**: Check `~/.recall/logs/server.log`. Most common: port 8765 already in use. Set `RECALL_PORT`.

**Hooks not firing**: Verify `~/.claude/settings.json` has the hook entries. Run `python3 ~/.recall/hooks/session-start.py` manually to test.

**No results from queries**: Collections might be empty. Write some initial context manually, or wait a few sessions to build up memory.

**Slow on CPU**: Expected ~130ms per query. If significantly slower, check CPU isn't saturated.

## License

MIT
