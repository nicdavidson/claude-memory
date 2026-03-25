#!/usr/bin/env bash
#
# Recall Studio - Overnight Build Runner
#
# Gives a local model the full SPEC.md and lets it build Recall Studio
# from scratch. Designed to run unattended for 8+ hours.
#
# Usage:
#   ./studio/run-overnight.sh                    # Default: qwen3.5:27b
#   ./studio/run-overnight.sh qwen3-coder:30b    # Specify model
#
# Output: studio/api.py and studio/index.html

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_DIR="$(dirname "$SCRIPT_DIR")"
MODEL="${1:-qwen3.5:27b}"
TIMESTAMP=$(date +%Y%m%d_%H%M%S)
LOG_DIR="$REPO_DIR/studio/logs"
LOG_FILE="$LOG_DIR/build_${MODEL//[:\/]/_}_${TIMESTAMP}.log"

mkdir -p "$LOG_DIR"

echo "╔══════════════════════════════════════════╗"
echo "║  Recall Studio - Overnight Build         ║"
echo "╚══════════════════════════════════════════╝"
echo ""
echo "  Model:     $MODEL"
echo "  Log:       $LOG_FILE"
echo "  Started:   $(date)"
echo ""

# Ensure model is available
if ! ollama list | grep -q "${MODEL%%:*}"; then
    echo "[!] Model $MODEL not found in ollama. Pulling..."
    ollama pull "$MODEL"
fi

# Initialize git in studio dir for Aider tracking
cd "$REPO_DIR"
if [ ! -d "$SCRIPT_DIR/.git" ]; then
    # Aider works best with a git repo
    cd "$SCRIPT_DIR"
    git init
    git add SPEC.md
    git commit -m "Initial spec for Recall Studio" 2>/dev/null || true
    cd "$REPO_DIR"
fi

cd "$SCRIPT_DIR"

# Create empty target files so Aider knows about them
touch api.py index.html requirements.txt

git add api.py index.html requirements.txt 2>/dev/null || true
git commit -m "Empty target files" 2>/dev/null || true

# Build the prompt
PROMPT="Read SPEC.md completely. This is your full specification.

Build Recall Studio according to the spec. You need to create:

1. api.py - The FastAPI backend. It should:
   - Serve index.html at /
   - Proxy requests to the Recall service at http://localhost:8765
   - Query the SQLite reporting DB directly at ~/.recall/recall.db
   - Implement ALL /api/* endpoints listed in the spec
   - Handle errors gracefully (Recall service down, empty DB, etc.)
   - Be runnable with: uvicorn api:app --port 8766

2. index.html - The complete single-page application. It should:
   - Contain ALL CSS in a <style> tag
   - Contain ALL JavaScript in a <script> tag
   - Follow the design language EXACTLY (colors, fonts, layout patterns)
   - Implement ALL 7 views: Dashboard, Explorer, Ingestion, Analytics, Collections, Sessions, Health
   - Canvas-based charts (NO chart libraries)
   - Responsive design
   - Auto-refresh where specified
   - Work with empty data (show 'No data yet' states)

3. requirements.txt - Python dependencies for the backend

Start with api.py (the backend), implement ALL endpoints. Then build index.html (the frontend) with ALL views and functionality. This is a large project - work methodically through each section of the spec.

IMPORTANT: Follow the design language exactly. Dark sci-fi console aesthetic. Colors: amber #f5a623, cyan #00d4ff on dark navy #0a0e1a. Fonts: Rajdhani for headers, JetBrains Mono for data. No CSS frameworks, no JS frameworks, no chart libraries."

echo "[+] Starting Aider build..."
echo "[+] This will take several hours. Check progress with:"
echo "    tail -f $LOG_FILE"
echo ""

# Run Aider with the model
python3 -m aider \
    --model "ollama_chat/$MODEL" \
    --edit-format whole \
    --yes-always \
    --no-auto-commits \
    --no-pretty \
    --map-tokens 4096 \
    --no-analytics \
    --no-detect-urls \
    --read SPEC.md \
    --file api.py \
    --file index.html \
    --file requirements.txt \
    --message "$PROMPT" \
    2>&1 | tee "$LOG_FILE"

echo ""
echo "[+] Build complete at $(date)"
echo "[+] Log: $LOG_FILE"
echo ""

# Check what was produced
echo "=== Results ==="
for f in api.py index.html requirements.txt; do
    if [ -s "$f" ]; then
        LINES=$(wc -l < "$f")
        echo "  $f: $LINES lines"
    else
        echo "  $f: EMPTY (build may have failed)"
    fi
done
echo ""

# If files have content, commit the result
if [ -s api.py ] && [ -s index.html ]; then
    git add api.py index.html requirements.txt
    git commit -m "Recall Studio built by $MODEL ($(date +%Y-%m-%d))" 2>/dev/null || true
    echo "[+] Results committed to git"
else
    echo "[!] Some files are empty - check the log for errors"
fi
