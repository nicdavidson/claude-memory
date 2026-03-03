#!/usr/bin/env bash
#
# claude-memory installer
#
# Sets up semantic memory for Claude Code:
#   1. Creates ~/.claude-memory/ directory structure
#   2. Installs Python dependencies (in a venv)
#   3. Installs hooks into ~/.claude/hooks/
#   4. Registers hooks in ~/.claude/settings.json
#   5. Starts the memory server
#   6. Smoke test
#
# Usage:
#   ./install.sh          # Full install
#   ./install.sh --hooks  # Only install/update hooks (server already running)
#   ./install.sh --server # Only start/restart server

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SMEM_HOME="${SMEM_HOME:-$HOME/.claude-memory}"
HOOKS_DIR="$HOME/.claude/hooks"
SETTINGS_FILE="$HOME/.claude/settings.json"
VENV_DIR="$SMEM_HOME/venv"
PORT="${SMEM_PORT:-8765}"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

info()  { echo -e "${GREEN}[+]${NC} $1"; }
warn()  { echo -e "${YELLOW}[!]${NC} $1"; }
error() { echo -e "${RED}[x]${NC} $1"; }

# ── Parse args ─────────────────────────────────────────────────
HOOKS_ONLY=false
SERVER_ONLY=false
for arg in "$@"; do
    case "$arg" in
        --hooks)  HOOKS_ONLY=true ;;
        --server) SERVER_ONLY=true ;;
    esac
done

# ── Pre-flight checks ─────────────────────────────────────────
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

info "Python $PY_VERSION found"

# ── Create directory structure ─────────────────────────────────
if [ "$HOOKS_ONLY" = false ]; then
    info "Creating $SMEM_HOME/"
    mkdir -p "$SMEM_HOME"/{logs,chromadb}
fi

# ── Install Python dependencies ────────────────────────────────
if [ "$HOOKS_ONLY" = false ]; then
    if [ ! -d "$VENV_DIR" ]; then
        info "Creating virtual environment..."
        python3 -m venv "$VENV_DIR"
    fi

    info "Installing dependencies (this may take a minute on first run)..."
    "$VENV_DIR/bin/pip" install -q --upgrade pip
    "$VENV_DIR/bin/pip" install -q -r "$SCRIPT_DIR/server/requirements.txt"
    info "Dependencies installed"
fi

# ── Install hooks ──────────────────────────────────────────────
if [ "$SERVER_ONLY" = false ]; then
    info "Installing hooks to $HOOKS_DIR/"
    mkdir -p "$HOOKS_DIR"

    for hook in session-start session-end user-prompt pre-compact; do
        cp "$SCRIPT_DIR/hooks/${hook}.py" "$HOOKS_DIR/smem-${hook}.py"
    done
    info "Hooks installed (smem-session-start.py, smem-session-end.py, smem-user-prompt.py, smem-pre-compact.py)"

    # ── Register hooks in settings.json ────────────────────────
    info "Registering hooks in $SETTINGS_FILE"
    mkdir -p "$(dirname "$SETTINGS_FILE")"

    # Build the hooks config we want to add
    HOOK_CONFIG=$(cat <<'HOOKJSON'
{
  "SessionStart": [
    {
      "matcher": "*",
      "hooks": [{"type": "command", "command": "python3 HOOKS_DIR/smem-session-start.py"}]
    }
  ],
  "UserPromptSubmit": [
    {
      "hooks": [{"type": "command", "command": "python3 HOOKS_DIR/smem-user-prompt.py"}]
    }
  ],
  "PreCompact": [
    {
      "matcher": "*",
      "hooks": [{"type": "command", "command": "python3 HOOKS_DIR/smem-pre-compact.py"}]
    }
  ],
  "Stop": [
    {
      "matcher": "*",
      "hooks": [{"type": "command", "command": "python3 HOOKS_DIR/smem-session-end.py"}]
    }
  ]
}
HOOKJSON
)
    # Replace placeholder with actual path
    HOOK_CONFIG=$(echo "$HOOK_CONFIG" | sed "s|HOOKS_DIR|$HOOKS_DIR|g")

    if [ -f "$SETTINGS_FILE" ]; then
        # Backup existing settings
        cp "$SETTINGS_FILE" "${SETTINGS_FILE}.backup.$(date +%s)"
        info "Backed up existing settings.json"

        # Merge hooks into existing settings using Python
        python3 -c "
import json, sys

existing = json.load(open('$SETTINGS_FILE'))
new_hooks = json.loads('''$HOOK_CONFIG''')

hooks = existing.get('hooks', {})
for event, config in new_hooks.items():
    if event not in hooks:
        hooks[event] = config
    else:
        # Check if our hook is already registered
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
        # Create new settings file
        echo "{\"hooks\": $(echo "$HOOK_CONFIG")}" | python3 -m json.tool > "$SETTINGS_FILE"
    fi
    info "Hooks registered in settings.json"
fi

# ── Start server ───────────────────────────────────────────────
if [ "$HOOKS_ONLY" = false ]; then
    # Check if server is already running
    if curl -s "http://localhost:${PORT}/health" 2>/dev/null | grep -q ok; then
        warn "Server already running on port $PORT"
    else
        info "Starting memory server on port $PORT..."

        # Kill any stale process on our port
        lsof -ti:"$PORT" 2>/dev/null | xargs kill -9 2>/dev/null || true
        sleep 1

        SMEM_HOME="$SMEM_HOME" SMEM_PORT="$PORT" \
            nohup "$VENV_DIR/bin/python3" "$SCRIPT_DIR/server/service.py" \
            > "$SMEM_HOME/logs/server.log" 2>&1 &
        SERVER_PID=$!
        echo "$SERVER_PID" > "$SMEM_HOME/server.pid"

        # Wait for server to be ready
        info "Waiting for server to load embedding model..."
        for i in $(seq 1 60); do
            if curl -s "http://localhost:${PORT}/health" 2>/dev/null | grep -q ok; then
                info "Server ready (${i}s)"
                break
            fi
            if ! kill -0 "$SERVER_PID" 2>/dev/null; then
                error "Server died! Check $SMEM_HOME/logs/server.log"
                exit 1
            fi
            sleep 2
        done

        if ! curl -s "http://localhost:${PORT}/health" 2>/dev/null | grep -q ok; then
            error "Server didn't start within 120s. Check $SMEM_HOME/logs/server.log"
            exit 1
        fi
    fi

    # ── Smoke test ─────────────────────────────────────────────
    info "Running smoke test..."

    # Write a test document
    WRITE_RESULT=$(curl -s -X POST "http://localhost:${PORT}/ingest" \
        -H "Content-Type: application/json" \
        -d '{"content": "claude-memory installation test document", "collection": "memory_personal", "metadata": {"type": "test"}}')

    if echo "$WRITE_RESULT" | grep -q '"success":true'; then
        info "Write: OK"
    else
        error "Write failed: $WRITE_RESULT"
        exit 1
    fi

    # Query it back
    QUERY_RESULT=$(curl -s -X POST "http://localhost:${PORT}/query" \
        -H "Content-Type: application/json" \
        -d '{"query": "installation test", "collection": "memory_personal", "top_k": 1}')

    if echo "$QUERY_RESULT" | grep -q '"results"'; then
        info "Query: OK"
    else
        error "Query failed: $QUERY_RESULT"
        exit 1
    fi
fi

# ── Done ───────────────────────────────────────────────────────
echo ""
info "claude-memory installed successfully!"
echo ""
echo "  Data:    $SMEM_HOME/"
echo "  Server:  http://localhost:$PORT"
echo "  Hooks:   $HOOKS_DIR/smem-*.py"
echo "  Logs:    $SMEM_HOME/logs/"
echo ""
echo "  Open a new Claude Code session — memory hooks will fire automatically."
echo ""
echo "  To write memories from your CLAUDE.md or code:"
echo "    from client.smem import query, write"
echo "    write('what you learned', topic='bug-fix')"
echo ""
echo "  To stop the server:"
echo "    kill \$(cat $SMEM_HOME/server.pid)"
echo ""
