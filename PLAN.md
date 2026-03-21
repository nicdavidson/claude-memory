# Recall — Overhaul Plan

## Rename: claude-memory → Recall

Rebrand throughout: file names, variable names, paths, README, install script.
- Default data dir: `~/.recall/` (was `~/.claude-memory/`)
- Env prefix: `RECALL_` (was `SMEM_`)
- Service name: `recall-server` / `recall`
- Client import: `from recall import query, write, stats`
- All references to "claude-memory" and "smem" updated

---

## 1. SQLite Reporting DB

**Why:** JSONL is append-only and unindexed. Can't trend, can't correlate, can't answer "how many queries did I run last week?" without reading the whole file. SQLite gives us instant reporting with zero infrastructure.

**Schema (file: `server/schema.sql`):**

```sql
-- Every query and write operation
CREATE TABLE operations (
    id INTEGER PRIMARY KEY,
    ts DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    action TEXT NOT NULL,          -- query, query_all, write, delete
    collection TEXT NOT NULL,
    caller TEXT,                   -- hook:session-start, hook:user-prompt, client, etc.
    session_id TEXT,
    latency_ms REAL,
    status TEXT DEFAULT 'success', -- success, error, duplicate, skipped
    result_count INTEGER,
    top_distance REAL,
    content_len INTEGER,
    topic TEXT,
    error_msg TEXT
);

-- Hook lifecycle events
CREATE TABLE hook_events (
    id INTEGER PRIMARY KEY,
    ts DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    hook_type TEXT NOT NULL,       -- session_start, user_prompt, pre_compact, session_end
    session_id TEXT,
    files_modified INTEGER DEFAULT 0,
    user_turns INTEGER DEFAULT 0,
    memories_written INTEGER DEFAULT 0,
    decisions_extracted INTEGER DEFAULT 0,
    latency_ms REAL
);

-- Daily collection snapshots (populated by server background task)
CREATE TABLE collection_snapshots (
    id INTEGER PRIMARY KEY,
    ts DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    collection TEXT NOT NULL,
    doc_count INTEGER,
    UNIQUE(ts, collection)
);

-- Session summary tracking
CREATE TABLE sessions (
    id INTEGER PRIMARY KEY,
    session_id TEXT UNIQUE NOT NULL,
    started_at DATETIME,
    ended_at DATETIME,
    cwd TEXT,
    user_turns INTEGER,
    queries_issued INTEGER DEFAULT 0,
    memories_written INTEGER DEFAULT 0
);
```

**DB location:** `~/.recall/recall.db`

**How it integrates:**
- Service writes to SQLite on every /ingest and /query call (in addition to existing JSONL for backward compat)
- Hooks write their lifecycle events after completing their work
- New endpoint: `GET /reporting` returns structured stats from SQLite
- Client `stats()` function queries SQLite instead of parsing JSONL
- Install script creates the DB with schema on first run

---

## 2. Document Ingestion Tool

**File: `tools/ingest-docs.py`**

Simple CLI that takes a directory and bulk-loads it into a collection:

```bash
python3 tools/ingest-docs.py ./docs --collection my_docs
python3 tools/ingest-docs.py ./src --collection codebase --extensions .py,.js,.ts
```

Features:
- Recursively walks directory
- Chunks files by heading (markdown) or by line count (code)
- Supports: .md, .txt, .py, .js, .ts, .go, .rs, .java
- Shows progress bar (tqdm)
- Reports: files processed, chunks created, duplicates skipped
- Configurable chunk size (default 500 lines for code, heading-based for markdown)

---

## 3. Cleanup/Maintenance Tool

**File: `tools/cleanup.py`**

```bash
python3 tools/cleanup.py                    # Show stats + recommendations
python3 tools/cleanup.py --prune-duplicates # Remove content-hash duplicates
python3 tools/cleanup.py --prune-stale 90   # Remove entries older than 90 days
python3 tools/cleanup.py --collection X     # Target specific collection
```

Features:
- Collection stats (count, oldest/newest entry, avg content length)
- Duplicate detection by content hash
- Stale entry pruning by age
- Dry-run mode by default (--confirm to execute)
- Quality report: flag short entries (<50 chars), flag generic entries matching common patterns

---

## 4. Systemd Unit File

**File: `recall.service`**

```ini
[Unit]
Description=Recall - Semantic Memory Service
After=network.target

[Service]
Type=simple
User=%i
Environment=RECALL_HOME=%h/.recall
ExecStart=%h/.recall/venv/bin/python3 /path/to/server/service.py
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
```

Install script offers to install it. README documents manual setup.

---

## 5. Backport Production Improvements

From our running Starship production version:
- **Verbose stderr logging in hooks** — each hook prints what it's doing (helps debugging for new users)
- **Collection size tracking** — log doc count with each operation
- **Better session-start context** — support a configurable "project notes" file path (generalized from Ship's Log)

---

## 6. Cleanup & Fixes

- Remove Apple Silicon MPS references (we can't test it)
- Add `.env.example` with all configurable env vars
- Fix FastAPI `@app.on_event("startup")` deprecation → use lifespan context manager
- Update `.gitignore` for runtime data (*.db, logs/, chromadb/, venv/)
- Clean up requirements.txt (pin versions)

---

## 7. README Overhaul

- Rebrand to Recall
- Add reporting section (show what the SQLite DB gives you)
- Add doc ingestion section
- Add cleanup/maintenance section
- Remove Apple Silicon from the GPU table
- Update architecture diagram
- Add "Writing Good Memories" section (already exists, keep it)

---

## File Structure (after overhaul)

```
recall/
├── README.md
├── LICENSE
├── install.sh
├── recall.service          # NEW: systemd unit
├── .env.example            # NEW: env var template
├── .gitignore
├── settings.json.example
├── server/
│   ├── service.py          # Updated: SQLite integration, lifespan, reporting endpoint
│   ├── schema.sql          # NEW: SQLite schema
│   └── requirements.txt    # Updated: pinned versions
├── client/
│   └── recall.py           # Renamed from smem.py, updated imports
├── hooks/
│   ├── session-start.py    # Updated: verbose logging, SQLite writes
│   ├── session-end.py      # Updated: verbose logging, SQLite writes
│   ├── user-prompt.py      # Updated: verbose logging, SQLite writes
│   └── pre-compact.py      # Updated: verbose logging, SQLite writes
└── tools/                  # NEW directory
    ├── ingest-docs.py      # NEW: bulk document ingestion
    └── cleanup.py          # NEW: maintenance/dedup/pruning
```
