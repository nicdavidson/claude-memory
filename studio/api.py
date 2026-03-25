from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import HTMLResponse, JSONResponse
import aiohttp
import os

app = FastAPI(title="Recall Studio")
RECALL_URL = "http://localhost:8765"

# Serve frontend
@app.get("/")
async def serve_frontend():
    with open("index.html", "r") as f:
        return HTMLResponse(content=f.read(), status_code=200)

# Proxy and extend Recall API
async def _fetch_recall(endpoint, method="GET", json_data=None):
    async with aiohttp.ClientSession() as session:
        try:
            if method == "GET":
                async with session.get(f"{RECALL_URL}{endpoint}") as resp:
                    return await resp.json()
            elif method == "POST":
                async with session.post(f"{RECALL_URL}{endpoint}", json=json_data) as resp:
                    return await resp.json()
            elif method == "DELETE":
                async with session.delete(f"{RECALL_URL}{endpoint}") as resp:
                    return await resp.json()
        except Exception as e:
            raise HTTPException(status_code=503, detail=f"Recall service error: {str(e)}")

@app.get("/api/status")
async def get_status():
    try:
        return await _fetch_recall("/")
    except:
        return {"service": "Recall", "status": "unavailable", "gpu": "N/A", "collections": []}

@app.get("/api/collections")
async def get_collections():
    return await _fetch_recall("/collections")

@app.post("/api/ingest")
async def ingest_memory(data: dict):
    if "metadata" in data and isinstance(data["metadata"].get("tags"), list):
        data["metadata"]["tags"] = ",".join(data["metadata"]["tags"])
    return await _fetch_recall("/ingest", method="POST", json_data=data)

@app.post("/api/query")
async def query_memory(data: dict):
    return await _fetch_recall("/query", method="POST", json_data=data)



@app.get("/api/stats")
async def get_stats():
    return await _fetch_recall("/stats")

@app.delete("/api/collection/{name}")
async def delete_collection(name: str, confirm: str = ""):
    endpoint = f"/collection/{name}?confirm={confirm}" if confirm else f"/collection/{name}"
    return await _fetch_recall(endpoint, method="DELETE")

@app.delete("/api/collection/{name}/document/{doc_id}")
async def delete_document(name: str, doc_id: str):
    return await _fetch_recall(f"/collection/{name}/document/{doc_id}", method="DELETE")

# Aggregated dashboard data
@app.get("/api/dashboard")
async def get_dashboard_data():
    try:
        status = await _fetch_recall("/")
        collections = await _fetch_recall("/collections")
        stats = await _fetch_recall("/stats")
        recent_activity = stats.get("recent", []) if stats else []
        collection_sizes = {col["name"]: col["count"] for col in (collections.get("collections", []) or [])}
        return {
            "status": status,
            "collections": collections,
            "stats": stats,
            "recent_activity": recent_activity,
            "collection_sizes": collection_sizes
        }
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Failed to aggregate dashboard data: {str(e)}")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=9000)
