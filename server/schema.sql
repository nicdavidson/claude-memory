-- Recall reporting database schema
-- Auto-created by install.sh or service startup

CREATE TABLE IF NOT EXISTS operations (
    id INTEGER PRIMARY KEY,
    ts DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    action TEXT NOT NULL,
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

CREATE INDEX IF NOT EXISTS idx_ops_ts ON operations(ts);
CREATE INDEX IF NOT EXISTS idx_ops_action ON operations(action);
CREATE INDEX IF NOT EXISTS idx_ops_session ON operations(session_id);

CREATE TABLE IF NOT EXISTS hook_events (
    id INTEGER PRIMARY KEY,
    ts DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    hook_type TEXT NOT NULL,
    session_id TEXT,
    files_modified INTEGER DEFAULT 0,
    user_turns INTEGER DEFAULT 0,
    memories_written INTEGER DEFAULT 0,
    decisions_extracted INTEGER DEFAULT 0,
    latency_ms REAL
);

CREATE INDEX IF NOT EXISTS idx_hook_ts ON hook_events(ts);
CREATE INDEX IF NOT EXISTS idx_hook_session ON hook_events(session_id);

CREATE TABLE IF NOT EXISTS collection_snapshots (
    id INTEGER PRIMARY KEY,
    ts DATE NOT NULL DEFAULT (date('now')),
    collection TEXT NOT NULL,
    doc_count INTEGER
);

CREATE INDEX IF NOT EXISTS idx_snap_ts ON collection_snapshots(ts);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY,
    session_id TEXT UNIQUE NOT NULL,
    started_at DATETIME,
    ended_at DATETIME,
    cwd TEXT,
    user_turns INTEGER,
    queries_issued INTEGER DEFAULT 0,
    memories_written INTEGER DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_sess_id ON sessions(session_id);
