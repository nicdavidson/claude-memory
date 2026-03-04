#!/usr/bin/env python3
"""
Recall - Cleanup & Maintenance Tool

Maintenance operations for Recall collections:
- Dedup: find and remove duplicate entries (by content hash)
- Prune: remove entries older than N days
- Stats: show collection sizes and storage info
- Vacuum: compact the SQLite reporting DB

All destructive operations support --dry-run.

Usage:
  # Show stats for all collections
  python tools/cleanup.py stats

  # Find duplicates in a collection
  python tools/cleanup.py dedup memory_milo --dry-run

  # Remove duplicates
  python tools/cleanup.py dedup memory_milo

  # Prune entries older than 90 days
  python tools/cleanup.py prune memory_milo --older-than 90

  # Vacuum the reporting DB
  python tools/cleanup.py vacuum
"""

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
import urllib.request

RECALL_URL = os.environ.get("RECALL_URL", "http://localhost:8765")
RECALL_HOME = Path(os.environ.get("RECALL_HOME", Path.home() / ".recall"))
DB_PATH = RECALL_HOME / "recall.db"


def api_get(path: str):
    try:
        req = urllib.request.Request(f"{RECALL_URL}{path}", method="GET")
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read())
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return None


def api_delete(path: str) -> bool:
    try:
        req = urllib.request.Request(f"{RECALL_URL}{path}", method="DELETE")
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status == 200
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return False


def api_query_all(collection: str, query: str = "", top_k: int = 500) -> list:
    """Fetch documents from a collection. Empty query returns by insertion order."""
    try:
        # Use a generic query to pull back documents
        payload = json.dumps({
            "query": query or "session summary decisions working state document",
            "collection": collection,
            "top_k": top_k,
        }).encode()
        req = urllib.request.Request(
            f"{RECALL_URL}/query", data=payload,
            headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read())
            return data.get("results", [])
    except Exception as e:
        print(f"Error querying {collection}: {e}", file=sys.stderr)
        return []


def cmd_stats(args):
    """Show collection statistics."""
    data = api_get("/collections")
    if not data:
        print("Could not reach Recall service")
        return

    collections = data.get("collections", {})
    print(f"Collections ({len(collections)}):\n")
    total = 0
    for name, count in sorted(collections.items()):
        print(f"  {name:30s}  {count:6d} docs")
        total += count
    print(f"  {'TOTAL':30s}  {total:6d} docs")

    # SQLite reporting stats
    if DB_PATH.exists():
        print(f"\nReporting DB: {DB_PATH}")
        try:
            conn = sqlite3.connect(str(DB_PATH))
            ops = conn.execute("SELECT COUNT(*) FROM operations").fetchone()[0]
            hooks = conn.execute("SELECT COUNT(*) FROM hook_events").fetchone()[0]
            size_bytes = DB_PATH.stat().st_size
            size_mb = size_bytes / (1024 * 1024)
            print(f"  Operations logged: {ops}")
            print(f"  Hook events logged: {hooks}")
            print(f"  DB size: {size_mb:.2f} MB")
            conn.close()
        except Exception as e:
            print(f"  Error reading DB: {e}")

    # JSONL log stats
    usage_log = RECALL_HOME / "logs" / "usage.jsonl"
    if usage_log.exists():
        line_count = sum(1 for _ in open(usage_log))
        size_mb = usage_log.stat().st_size / (1024 * 1024)
        print(f"\nUsage log: {usage_log}")
        print(f"  Entries: {line_count}")
        print(f"  Size: {size_mb:.2f} MB")


def cmd_dedup(args):
    """Find and remove duplicate documents in a collection."""
    collection = args.collection
    print(f"Scanning {collection} for duplicates...")

    results = api_query_all(collection, top_k=1000)
    if not results:
        print("No documents found (or service unreachable)")
        return

    print(f"  Retrieved {len(results)} documents")

    # Group by content hash
    seen = {}
    duplicates = []
    for doc in results:
        content = doc.get("content", "").strip()
        if not content:
            continue
        h = hashlib.sha256(content.encode()).hexdigest()[:16]
        doc_id = doc.get("id", "")
        if h in seen:
            duplicates.append({"id": doc_id, "hash": h, "preview": content[:80],
                               "original_id": seen[h]})
        else:
            seen[h] = doc_id

    if not duplicates:
        print(f"  No duplicates found in {len(results)} documents")
        return

    print(f"\n  Found {len(duplicates)} duplicates:")
    for dup in duplicates:
        print(f"    {dup['id'][:12]}... -> duplicate of {dup['original_id'][:12]}...")
        print(f"      {dup['preview']}...")

    if args.dry_run:
        print(f"\n  DRY RUN - would remove {len(duplicates)} duplicates")
        return

    removed = 0
    for dup in duplicates:
        if api_delete(f"/collection/{collection}/document/{dup['id']}"):
            removed += 1
        else:
            print(f"    Failed to remove {dup['id'][:12]}...")

    print(f"\n  Removed {removed}/{len(duplicates)} duplicates")


def cmd_prune(args):
    """Remove entries older than N days."""
    collection = args.collection
    cutoff_days = args.older_than
    cutoff_date = (datetime.now() - timedelta(days=cutoff_days)).strftime("%Y-%m-%d")

    print(f"Pruning {collection} - removing entries older than {cutoff_days} days "
          f"(before {cutoff_date})...")

    results = api_query_all(collection, top_k=1000)
    if not results:
        print("No documents found")
        return

    to_remove = []
    for doc in results:
        meta = doc.get("metadata", {})
        date = meta.get("date", "") or meta.get("ingested", "")
        if date and date < cutoff_date:
            to_remove.append({
                "id": doc.get("id", ""),
                "date": date,
                "preview": doc.get("content", "")[:60],
            })

    if not to_remove:
        print(f"  No entries older than {cutoff_days} days found")
        return

    print(f"  Found {len(to_remove)} entries to prune:")
    for entry in to_remove[:10]:
        print(f"    [{entry['date']}] {entry['preview']}...")
    if len(to_remove) > 10:
        print(f"    ... and {len(to_remove) - 10} more")

    if args.dry_run:
        print(f"\n  DRY RUN - would remove {len(to_remove)} entries")
        return

    removed = 0
    for entry in to_remove:
        if api_delete(f"/collection/{collection}/document/{entry['id']}"):
            removed += 1

    print(f"\n  Removed {removed}/{len(to_remove)} entries")


def cmd_vacuum(args):
    """Compact the SQLite reporting DB."""
    if not DB_PATH.exists():
        print(f"No reporting DB at {DB_PATH}")
        return

    size_before = DB_PATH.stat().st_size
    try:
        conn = sqlite3.connect(str(DB_PATH))
        conn.execute("VACUUM")
        conn.close()
    except Exception as e:
        print(f"Error: {e}")
        return

    size_after = DB_PATH.stat().st_size
    saved = size_before - size_after
    print(f"Vacuumed {DB_PATH.name}")
    print(f"  Before: {size_before / 1024:.1f} KB")
    print(f"  After:  {size_after / 1024:.1f} KB")
    print(f"  Saved:  {saved / 1024:.1f} KB")


def main():
    parser = argparse.ArgumentParser(description="Recall maintenance tool")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("stats", help="Show collection and reporting statistics")

    p_dedup = sub.add_parser("dedup", help="Find and remove duplicate entries")
    p_dedup.add_argument("collection", help="Collection to deduplicate")
    p_dedup.add_argument("--dry-run", action="store_true",
                         help="Show duplicates without removing them")

    p_prune = sub.add_parser("prune", help="Remove old entries")
    p_prune.add_argument("collection", help="Collection to prune")
    p_prune.add_argument("--older-than", type=int, default=90,
                         help="Remove entries older than N days (default: 90)")
    p_prune.add_argument("--dry-run", action="store_true",
                         help="Show entries without removing them")

    p_vacuum = sub.add_parser("vacuum", help="Compact the SQLite reporting DB")

    args = parser.parse_args()

    commands = {
        "stats": cmd_stats,
        "dedup": cmd_dedup,
        "prune": cmd_prune,
        "vacuum": cmd_vacuum,
    }
    commands[args.command](args)


if __name__ == "__main__":
    main()
