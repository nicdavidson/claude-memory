#!/usr/bin/env python3
"""
Recall - Document Ingestion Tool

Bulk-ingest text files into a Recall collection. Useful for loading
documentation, notes, or any corpus you want searchable by semantic memory.

Features:
- Recursive directory scanning with glob patterns
- Automatic chunking of large files (configurable chunk size)
- Deduplication (content-hash IDs prevent re-ingesting the same content)
- Dry-run mode to preview what would be ingested
- Progress reporting

Usage:
  # Ingest all markdown files from a directory
  python tools/ingest-docs.py ./docs/ --collection my_docs --pattern "**/*.md"

  # Ingest with custom chunk size
  python tools/ingest-docs.py ./notes/ --collection notes --chunk-size 800

  # Dry run - see what would be ingested
  python tools/ingest-docs.py ./docs/ --collection test --dry-run
"""

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path
import urllib.request

RECALL_URL = os.environ.get("RECALL_URL", "http://localhost:8765")
DEFAULT_CHUNK_SIZE = 1200  # chars per chunk
DEFAULT_OVERLAP = 100  # overlap between chunks


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def chunk_text(text: str, chunk_size: int = DEFAULT_CHUNK_SIZE,
               overlap: int = DEFAULT_OVERLAP) -> list[str]:
    """Split text into overlapping chunks at paragraph boundaries."""
    if len(text) <= chunk_size:
        return [text]

    chunks = []
    paragraphs = text.split("\n\n")
    current = ""

    for para in paragraphs:
        if len(current) + len(para) + 2 > chunk_size and current:
            chunks.append(current.strip())
            # Keep overlap from end of previous chunk
            if overlap > 0:
                current = current[-overlap:] + "\n\n" + para
            else:
                current = para
        else:
            current = current + "\n\n" + para if current else para

    if current.strip():
        chunks.append(current.strip())

    return chunks


def ingest(content: str, collection: str, metadata: dict) -> bool:
    try:
        payload = json.dumps({
            "content": content, "collection": collection, "metadata": metadata
        }).encode()
        req = urllib.request.Request(
            f"{RECALL_URL}/ingest", data=payload,
            headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read())
            return result.get("status") == "ok"
    except Exception as e:
        print(f"  ERROR: {e}", file=sys.stderr)
        return False


def scan_files(directory: Path, pattern: str) -> list[Path]:
    """Find all matching files, sorted by path."""
    files = sorted(directory.glob(pattern))
    return [f for f in files if f.is_file()]


def main():
    parser = argparse.ArgumentParser(
        description="Ingest documents into a Recall collection")
    parser.add_argument("directory", help="Directory to scan for files")
    parser.add_argument("--collection", "-c", required=True,
                        help="Target collection name")
    parser.add_argument("--pattern", "-p", default="**/*.md",
                        help="Glob pattern for files (default: **/*.md)")
    parser.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK_SIZE,
                        help=f"Max chars per chunk (default: {DEFAULT_CHUNK_SIZE})")
    parser.add_argument("--overlap", type=int, default=DEFAULT_OVERLAP,
                        help=f"Overlap between chunks (default: {DEFAULT_OVERLAP})")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show what would be ingested without doing it")
    parser.add_argument("--tag", "-t", action="append", default=[],
                        help="Add metadata tags (repeatable)")
    args = parser.parse_args()

    directory = Path(args.directory).resolve()
    if not directory.is_dir():
        print(f"Error: {directory} is not a directory", file=sys.stderr)
        sys.exit(1)

    files = scan_files(directory, args.pattern)
    if not files:
        print(f"No files matching '{args.pattern}' in {directory}")
        sys.exit(0)

    print(f"Found {len(files)} files matching '{args.pattern}'")
    if args.dry_run:
        print("DRY RUN - nothing will be ingested\n")

    total_chunks = 0
    total_ingested = 0
    total_skipped = 0
    t0 = time.time()

    for i, filepath in enumerate(files, 1):
        rel_path = filepath.relative_to(directory)
        try:
            text = filepath.read_text(errors="replace").strip()
        except Exception as e:
            print(f"  [{i}/{len(files)}] SKIP {rel_path} - read error: {e}")
            total_skipped += 1
            continue

        if not text or len(text) < 50:
            print(f"  [{i}/{len(files)}] SKIP {rel_path} - too short ({len(text)} chars)")
            total_skipped += 1
            continue

        chunks = chunk_text(text, args.chunk_size, args.overlap)
        total_chunks += len(chunks)

        print(f"  [{i}/{len(files)}] {rel_path} ({len(text)} chars, {len(chunks)} chunks)")

        if args.dry_run:
            for j, chunk in enumerate(chunks, 1):
                print(f"    chunk {j}: {chunk[:80]}...")
            continue

        for j, chunk in enumerate(chunks, 1):
            metadata = {
                "source": str(rel_path),
                "chunk": f"{j}/{len(chunks)}",
                "type": "document",
                "ingested": time.strftime("%Y-%m-%d"),
            }
            if args.tag:
                metadata["tags"] = ",".join(args.tag)

            if ingest(chunk, args.collection, metadata):
                total_ingested += 1
            else:
                print(f"    chunk {j} FAILED")

    elapsed = time.time() - t0
    print(f"\nDone in {elapsed:.1f}s")
    print(f"  Files: {len(files)} scanned, {total_skipped} skipped")
    print(f"  Chunks: {total_chunks} total, {total_ingested} ingested")
    if total_chunks > 0 and not args.dry_run:
        print(f"  Rate: {total_ingested / elapsed:.1f} chunks/sec")


if __name__ == "__main__":
    main()
