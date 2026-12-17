from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from services.local_config import load_local_settings

load_local_settings()

from api.route_api import agent_core, router as route_router


BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"


@asynccontextmanager
async def lifespan(app: FastAPI):
    with httpx.Client(trust_env=False) as client:
        agent_core.amap_client.http_client = client
        try:
            yield
        finally:
            agent_core.amap_client.http_client = None


app = FastAPI(
    lifespan=lifespan,
    title="MapAgent",
    description="基于 PDR (Planning-Decision-Reflection) 的地图智能体服务",
    version="0.2.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(route_router)

if WEB_DIR.exists():
    app.mount("/web", StaticFiles(directory=WEB_DIR), name="web")


@app.get("/")
async def root():
    index_path = WEB_DIR / "index.html"
    if index_path.exists():
        return FileResponse(index_path)
    return {"name": "MapAgent", "message": "PDR map agent is running.", "docs": "/docs"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=6006, reload=False)
