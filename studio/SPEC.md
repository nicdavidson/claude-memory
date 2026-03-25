# Recall Studio

## What This Is

A management UI for **Recall**, a semantic memory service that stores and retrieves text documents using vector embeddings. The Recall service is already running at `http://localhost:8765`. Your job is to build a web app that wraps it with a proper interface.

The application is two files:
- `api.py` — FastAPI backend that proxies and extends the Recall service API
- `index.html` — Single-page frontend (all HTML/CSS/JS in one file, no frameworks, no build tools)

## Design Direction

Dark theme. Sci-fi operations console aesthetic — think bridge of a starship, not a SaaS dashboard. Dense data displays, monospace fonts for data, clean hierarchy. Functional and atmospheric.

Use whatever design approach achieves this feel. No CSS frameworks (no Bootstrap, Tailwind, etc). No JS frameworks. Vanilla everything.

## The Recall Service API (already running at localhost:8765)

These are the existing endpoints you'll be talking to from your backend:

### GET /
Returns service info:
```json
{"service": "Crucible Semantic Memory", "status": "operational", "gpu": "NVIDIA GeForce GTX 1080", "collections": ["memory_ship", "memory_milo", ...]}
```

### POST /ingest
Store a document with semantic embedding.
```json
// Request
{"content": "text to store", "collection": "memory_milo", "metadata": {"topic": "debugging", "tags": ["python", "asyncio"]}}
// Response
{"success": true, "document_id": "abc123", "collection": "memory_milo"}
```

### POST /query
Semantic search — finds documents similar to the query text.
```json
// Request
{"query": "how did we fix the streaming bug", "collection": "memory_milo", "top_k": 10}
// Response
{"results": [{"content": "...", "metadata": {...}, "distance": 0.24, "id": "doc_id"}, ...], "query": "...", "collection": "memory_milo"}
```
Lower distance = better match. Under 0.3 is strong, 0.3-0.5 is decent, over 0.7 is weak.

### GET /collections
List all collections with document counts.
```json
{"collections": [{"name": "memory_milo", "count": 1342, "metadata": {"created_at": "..."}}, ...]}
```

### GET /reporting?days=30
Analytics from SQLite reporting database. Returns:
```json
{
  "period_days": 30,
  "total_operations": 5000,
  "by_action": {"query": {"count": 3000, "avg_latency": 124.5, "errors": 2, "duplicates": 0}, "ingest": {...}},
  "by_collection": {"memory_milo": 2000, "memory_ship": 1500, ...},
  "by_caller": {"hook:session-start": 45, "claude_code": 120, "matrix_bot": 80, ...},
  "hooks": {"session_start": {"count": 50, "total_writes": 30, "total_decisions": 15}, ...},
  "daily_trend": [{"day": "2026-03-01", "ops": 150, "queries": 100, "writes": 50}, ...],
  "recent_errors": [{"ts": "...", "action": "query", "collection": "...", "error_msg": "..."}, ...],
  "collection_sizes": {"memory_milo": {"count": 1342, "as_of": "2026-03-03"}, ...}
}
```

### GET /stats
Simple aggregate stats:
```json
{"total_calls": 5000, "queries": 3000, "writes": 2000, "errors": 5, "avg_query_latency_ms": 124.5, "avg_write_latency_ms": 89.2, "recent": [...]}
```

### DELETE /collection/{name}
Delete a collection. Protected collections require `?confirm=NUKE`.

### DELETE /collection/{name}/document/{doc_id}
Delete a single document.

## What the Studio Backend Should Do (api.py)

FastAPI app running on port 8766. It should:

1. **Serve the frontend** — serve `index.html` at `/`
2. **Proxy Recall endpoints** — wrap the Recall service API with studio-friendly routes
3. **Aggregate data** — combine data from multiple Recall endpoints into dashboard-ready responses
4. **Handle errors gracefully** — if Recall service is down, return useful error messages, don't crash

Dependencies: `fastapi`, `uvicorn`, `aiohttp` (for async HTTP to Recall service)

Run with: `uvicorn api:app --port 8766` or `python api.py`

## What the Frontend Should Have (index.html)

A single-page app with navigation between these views:

### Dashboard
Overview of the whole system. Show collection sizes, recent activity stats, operation trends over time. This is the landing page — make it informative at a glance.

### Memory Explorer
Browse and search memories across collections. Pick a collection, search by text (semantic search), see results with their content, metadata, and relevance scores. Support for viewing full document content and deleting individual documents.

### Write Memory
Form to manually write a new memory. Collection selector, content textarea, topic field, tags field. Show success/error feedback.

### Collections
View all collections, their sizes, and manage them. Create new collections, delete collections (with appropriate warnings for protected ones).

### System Health
Show whether the Recall service is up, basic system stats, service configuration.

## Technical Constraints

- `index.html` must be completely self-contained. All CSS in `<style>`, all JS in `<script>`. No external dependencies except Google Fonts (optional).
- No charting libraries. If you want charts, use canvas or SVG.
- The app should work gracefully when there's no data (empty collections, no operations history).
- All API calls from frontend go to the Studio backend (port 8766), not directly to Recall (port 8765).

## SQLite Reporting DB Schema (for reference if needed)

The Recall service uses a SQLite DB at `~/.recall/recall.db`:

```sql
CREATE TABLE operations (
    id INTEGER PRIMARY KEY,
    ts DATETIME DEFAULT CURRENT_TIMESTAMP,
    action TEXT NOT NULL,        -- 'query' or 'ingest'
    collection TEXT NOT NULL,
    caller TEXT,
    session_id TEXT,
    latency_ms REAL,
    status TEXT DEFAULT 'success',
    result_count INTEGER,
    top_distance REAL,
    content_len INTEGER,
    topic TEXT,
    error_msg TEXT
);

CREATE TABLE hook_events (
    id INTEGER PRIMARY KEY,
    ts DATETIME DEFAULT CURRENT_TIMESTAMP,
    hook_type TEXT NOT NULL,
    session_id TEXT,
    files_modified INTEGER DEFAULT 0,
    user_turns INTEGER DEFAULT 0,
    memories_written INTEGER DEFAULT 0,
    decisions_extracted INTEGER DEFAULT 0,
    latency_ms REAL
);

CREATE TABLE collection_snapshots (
    id INTEGER PRIMARY KEY,
    ts DATE DEFAULT (date('now')),
    collection TEXT NOT NULL,
    doc_count INTEGER
);
```
