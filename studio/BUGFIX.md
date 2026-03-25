# Bug Fixes for Recall Studio

Fix these bugs in the existing `api.py` and `index.html` files. Do NOT rewrite them from scratch — make targeted fixes only.

## Bug 1: `/api/reporting` returns 404

The Recall service at `localhost:8765` does NOT have a `/reporting` endpoint. The available endpoints are:
- `GET /` — service info
- `POST /ingest` — store document
- `POST /query` — semantic search
- `GET /collections` — list collections with counts
- `GET /stats` — aggregate stats (total_calls, queries, writes, errors, avg latencies, recent operations)
- `DELETE /collection/{name}` — delete collection
- `DELETE /collection/{name}/document/{doc_id}` — delete document

**Fix:** Remove the `/api/reporting` endpoint from `api.py` since there is no upstream endpoint to proxy.

## Bug 2: `/api/dashboard` has empty `recent_activity` and `collection_sizes`

These fields come from the broken `/reporting` endpoint.

**Fix:** In the `/api/dashboard` endpoint:
- Remove the `/reporting` call
- For `recent_activity`, use the `recent` list from `/stats` instead
- For `collection_sizes`, build it from the `/collections` response (name → count mapping)

## Bug 3: Tags metadata causes ChromaDB error

When writing a memory with tags, the frontend sends `metadata.tags` as a JSON array like `["python", "debug"]`. ChromaDB metadata only supports str, int, float, or bool values — not lists.

**Fix in `api.py`:** In the `/api/ingest` endpoint, before forwarding to Recall, check if `metadata.tags` is a list and convert it to a comma-separated string. Example: `["python", "debug"]` becomes `"python,debug"`.

## Bug 4: Frontend port mismatch

Check that all `fetchAPI` calls in `index.html` are hitting the correct Studio backend. The Studio runs on port 9000 but `api.py` says port 8766 in its `__main__` block. Make the `__main__` block use port 9000.

## Testing

After fixing, these should all work:

```bash
# Status
curl http://localhost:9000/api/status

# Collections
curl http://localhost:9000/api/collections

# Stats
curl http://localhost:9000/api/stats

# Dashboard (should have populated recent_activity and collection_sizes)
curl http://localhost:9000/api/dashboard

# Ingest with tags
curl -X POST http://localhost:9000/api/ingest \
  -H "Content-Type: application/json" \
  -d '{"content": "test memory", "collection": "memory_milo", "metadata": {"topic": "test", "tags": ["smoke", "test"]}}'

# Query
curl -X POST http://localhost:9000/api/query \
  -H "Content-Type: application/json" \
  -d '{"query": "test", "collection": "memory_milo", "top_k": 3}'
```
