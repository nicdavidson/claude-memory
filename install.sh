#!/usr/bin/env bash
#
# Recall - Semantic Memory for Claude Code
#
# Installer script:
#   1. Creates ~/.recall/ directory structure
#   2. Installs Python dependencies (in a venv)
#   3. Initializes SQLite reporting DB
#   4. Installs hooks into ~/.recall/hooks/
#   5. Registers hooks in ~/.claude/settings.json
#   6. Starts the memory server
#   7. Smoke test
#
# Usage:
#   ./install.sh          # Full install
#   ./install.sh --hooks  # Only install/update hooks
#   ./install.sh --server # Only start/restart server

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
RECALL_HOME="${RECALL_HOME:-$HOME/.recall}"
HOOKS_DIR="$RECALL_HOME/hooks"
SETTINGS_FILE="$HOME/.claude/settings.json"
VENV_DIR="$RECALL_HOME/venv"
PORT="${RECALL_PORT:-8765}"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

info()  { echo -e "${GREEN}[+]${NC} $1"; }
warn()  { echo -e "${YELLOW}[!]${NC} $1"; }
error() { echo -e "${RED}[x]${NC} $1"; }
header(){ echo -e "\n${BLUE}── $1 ──${NC}"; }

echo ""
echo -e "${BLUE}╔══════════════════════════════════════╗${NC}"
echo -e "${BLUE}║${NC}  ${GREEN}Recall${NC} - Semantic Memory for Claude  ${BLUE}║${NC}"
echo -e "${BLUE}╚══════════════════════════════════════╝${NC}"
echo ""

# ── Parse args ─────────────────────────────────────────────────
HOOKS_ONLY=false
SERVER_ONLY=false
for arg in "$@"; do
    case "$arg" in
        --hooks)  HOOKS_ONLY=true ;;
        --server) SERVER_ONLY=true ;;
        --help|-h)
            echo "Usage: ./install.sh [--hooks|--server]"
            echo "  --hooks   Only install/update hooks (server already running)"
            echo "  --server  Only start/restart server"
            exit 0
            ;;
    esac
done

# ── Pre-flight checks ─────────────────────────────────────────
header "Pre-flight"

if ! command -v python3 &>/dev/null; then
    error "python3 not found. Install Python 3.10+ first."
    exit 1
fi

PY_VERSION=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
PY_MAJOR=$(echo "$PY_VERSION" | cut -d. -f1)
PY_MINOR=$(echo "$PY_VERSION" | cut -d. -f2)
if [ "$PY_MAJOR" -lt 3 ] || ([ "$PY_MAJOR" -eq 3 ] && [ "$PY_MINOR" -lt 10 ]); then
    error "Python 3.10+ required (found $PY_VERSION)"
    exit 1
fi
info "Python $PY_VERSION"

# Check for GPU
if python3 -c "import torch; print(torch.cuda.is_available())" 2>/dev/null | grep -q True; then
    GPU_NAME=$(python3 -c "import torch; print(torch.cuda.get_device_name(0))" 2>/dev/null || echo "unknown")
    info "GPU detected: $GPU_NAME"
else
    warn "No GPU detected - will use CPU (slower embeddings, still works fine)"
fi

# ── Create directory structure ─────────────────────────────────
if [ "$HOOKS_ONLY" = false ]; then
    header "Directory Setup"
    info "Creating $RECALL_HOME/"
    mkdir -p "$RECALL_HOME"/{logs,chromadb,hooks}
fi

# ── Install Python dependencies ────────────────────────────────
if [ "$HOOKS_ONLY" = false ]; then
    header "Dependencies"
    if [ ! -d "$VENV_DIR" ]; then
        info "Creating virtual environment..."
        python3 -m venv "$VENV_DIR"
    fi

    info "Installing packages (may take a minute on first run)..."
    "$VENV_DIR/bin/pip" install -q --upgrade pip
    "$VENV_DIR/bin/pip" install -q -r "$SCRIPT_DIR/server/requirements.txt"
    info "Dependencies installed"
fi

# ── Initialize SQLite reporting DB ────────────────────────────
if [ "$HOOKS_ONLY" = false ]; then
    header "Reporting Database"
    DB_PATH="$RECALL_HOME/recall.db"
    if [ ! -f "$DB_PATH" ]; then
        info "Creating reporting database..."
        python3 -c "
import sqlite3
schema = open('$SCRIPT_DIR/server/schema.sql').read()
conn = sqlite3.connect('$DB_PATH')
conn.executescript(schema)
conn.close()
print('  Tables: operations, hook_events, collection_snapshots, sessions')
"
        info "Reporting DB initialized at $DB_PATH"
    else
        info "Reporting DB already exists at $DB_PATH"
    fi
fi

# ── Copy server files ────────────────────────────────────────
if [ "$HOOKS_ONLY" = false ]; then
    header "Server Files"
    mkdir -p "$RECALL_HOME/server"
    cp "$SCRIPT_DIR/server/service.py" "$RECALL_HOME/server/"
    cp "$SCRIPT_DIR/server/schema.sql" "$RECALL_HOME/server/"
    cp "$SCRIPT_DIR/server/requirements.txt" "$RECALL_HOME/server/"
    info "Server files copied to $RECALL_HOME/server/"

    mkdir -p "$RECALL_HOME/client"
    cp "$SCRIPT_DIR/client/recall.py" "$RECALL_HOME/client/"
    info "Client library copied to $RECALL_HOME/client/"

    mkdir -p "$RECALL_HOME/tools"
    cp "$SCRIPT_DIR/tools/"*.py "$RECALL_HOME/tools/"
    info "Tools copied to $RECALL_HOME/tools/"
fi

# ── Install hooks ──────────────────────────────────────────────
if [ "$SERVER_ONLY" = false ]; then
    header "Hooks"
    info "Installing hooks to $HOOKS_DIR/"
    mkdir -p "$HOOKS_DIR"

    cp "$SCRIPT_DIR/hooks/_common.py" "$HOOKS_DIR/"
    for hook in session-start session-end user-prompt pre-compact; do
        cp "$SCRIPT_DIR/hooks/${hook}.py" "$HOOKS_DIR/"
    done
    info "Hooks installed: _common.py, session-start.py, session-end.py, user-prompt.py, pre-compact.py"

    # ── Register hooks in settings.json ────────────────────────
    header "Hook Registration"
    info "Registering hooks in $SETTINGS_FILE"
    mkdir -p "$(dirname "$SETTINGS_FILE")"

    HOOK_CONFIG=$(cat <<HOOKJSON
{
  "SessionStart": [
    {
      "matcher": "*",
      "hooks": [{"type": "command", "command": "python3 $HOOKS_DIR/session-start.py"}]
    }
  ],
  "UserPromptSubmit": [
    {
      "hooks": [{"type": "command", "command": "python3 $HOOKS_DIR/user-prompt.py"}]
    }
  ],
  "PreCompact": [
    {
      "matcher": "*",
      "hooks": [{"type": "command", "command": "python3 $HOOKS_DIR/pre-compact.py"}]
    }
  ],
  "Stop": [
    {
      "matcher": "*",
      "hooks": [{"type": "command", "command": "python3 $HOOKS_DIR/session-end.py"}]
    }
  ]
}
HOOKJSON
)

    if [ -f "$SETTINGS_FILE" ]; then
        cp "$SETTINGS_FILE" "${SETTINGS_FILE}.backup.$(date +%s)"
        info "Backed up existing settings.json"

        python3 -c "
import json

existing = json.load(open('$SETTINGS_FILE'))
new_hooks = json.loads('''$HOOK_CONFIG''')

hooks = existing.get('hooks', {})
for event, config in new_hooks.items():
    if event not in hooks:
        hooks[event] = config
    else:
        existing_cmds = [h.get('command', '') for entry in hooks[event] for h in entry.get('hooks', [])]
        new_cmd = config[0]['hooks'][0]['command']
        if new_cmd not in existing_cmds:
            hooks[event].extend(config)

existing['hooks'] = hooks
with open('$SETTINGS_FILE', 'w') as f:
    json.dump(existing, f, indent=2)
    f.write('\n')
"
    else
        echo "{\"hooks\": $(echo "$HOOK_CONFIG")}" | python3 -m json.tool > "$SETTINGS_FILE"
    fi
    info "Hooks registered in settings.json"
fi

# ── Start server ───────────────────────────────────────────────
if [ "$HOOKS_ONLY" = false ]; then
    header "Server"

    if curl -s "http://localhost:${PORT}/health" 2>/dev/null | grep -q ok; then
        warn "Server already running on port $PORT"
    else
        info "Starting Recall server on port $PORT..."

        # Kill any stale process on our port
        lsof -ti:"$PORT" 2>/dev/null | xargs kill -9 2>/dev/null || true
        sleep 1

        RECALL_HOME="$RECALL_HOME" RECALL_PORT="$PORT" \
            nohup "$VENV_DIR/bin/uvicorn" \
            --app-dir "$RECALL_HOME/server" \
            service:app --host 0.0.0.0 --port "$PORT" \
            > "$RECALL_HOME/logs/server.log" 2>&1 &
        SERVER_PID=$!
        echo "$SERVER_PID" > "$RECALL_HOME/server.pid"

        info "Waiting for embedding model to load..."
        for i in $(seq 1 60); do
            if curl -s "http://localhost:${PORT}/health" 2>/dev/null | grep -q ok; then
                info "Server ready (${i}s)"
                break
            fi
            if ! kill -0 "$SERVER_PID" 2>/dev/null; then
                error "Server died! Check $RECALL_HOME/logs/server.log"
                exit 1
            fi
            sleep 2
        done

        if ! curl -s "http://localhost:${PORT}/health" 2>/dev/null | grep -q ok; then
            error "Server didn't start within 120s. Check $RECALL_HOME/logs/server.log"
            exit 1
        fi
    fi

    # ── Smoke test ─────────────────────────────────────────────
    header "Smoke Test"

    WRITE_RESULT=$(curl -s -X POST "http://localhost:${PORT}/ingest" \
        -H "Content-Type: application/json" \
        -d '{"content": "Recall installation smoke test", "collection": "recall_test", "metadata": {"type": "test"}}')

    if echo "$WRITE_RESULT" | grep -q '"status"'; then
        info "Write: OK"
    else
        error "Write failed: $WRITE_RESULT"
        exit 1
    fi

    QUERY_RESULT=$(curl -s -X POST "http://localhost:${PORT}/query" \
        -H "Content-Type: application/json" \
        -d '{"query": "installation test", "collection": "recall_test", "top_k": 1}')

    if echo "$QUERY_RESULT" | grep -q '"results"'; then
        info "Query: OK"
    else
        error "Query failed: $QUERY_RESULT"
        exit 1
    fi

    # Clean up test collection
    curl -s -X DELETE "http://localhost:${PORT}/collection/recall_test" >/dev/null 2>&1 || true
    info "Cleanup: OK"
fi

# ── Done ───────────────────────────────────────────────────────
echo ""
echo -e "${GREEN}╔══════════════════════════════════════╗${NC}"
echo -e "${GREEN}║${NC}  Recall installed successfully!      ${GREEN}║${NC}"
echo -e "${GREEN}╚══════════════════════════════════════╝${NC}"
echo ""
echo "  Home:    $RECALL_HOME/"
echo "  Server:  http://localhost:$PORT"
echo "  Hooks:   $HOOKS_DIR/"
echo "  DB:      $RECALL_HOME/recall.db"
echo "  Logs:    $RECALL_HOME/logs/"
echo ""
echo "  Open a new Claude Code session — memory hooks fire automatically."
echo ""
echo "  Client usage:"
echo "    from client.recall import query, write"
echo "    write('what you learned', topic='bug-fix')"
echo "    results = query('previous decisions about X')"
echo ""
echo "  Tools:"
echo "    python3 $RECALL_HOME/tools/ingest-docs.py ./docs/ -c my_docs"
echo "    python3 $RECALL_HOME/tools/cleanup.py stats"
echo ""
echo "  Stop server:"
echo "    kill \$(cat $RECALL_HOME/server.pid)"
echo ""
