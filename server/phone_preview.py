from contextlib import asynccontextmanager
import os
from secrets import compare_digest

import httpx
from fastapi import FastAPI, HTTPException, Request, Response


PREVIEW_ENDPOINTS = frozenset(("origin-search", "quick", "suggestion-feedback"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    key = os.environ.get("MAP_AGENT_PHONE_PREVIEW_KEY", "")
    if not key:
        raise RuntimeError("MAP_AGENT_PHONE_PREVIEW_KEY is required")
    app.state.preview_key = key.encode()
    async with httpx.AsyncClient(base_url="http://127.0.0.1:6008", timeout=42, trust_env=False) as planner:
        app.state.planner = planner
        yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/health")
async def health():
    return {"status": "ok", "service": "mapagent-phone-preview"}


@app.post("/api/route/{endpoint}")
async def forward(endpoint: str, request: Request) -> Response:
    if endpoint not in PREVIEW_ENDPOINTS:
        raise HTTPException(404)
    supplied_key = request.headers.get("X-MapAgent-Preview", "").encode()
    if not compare_digest(supplied_key, request.app.state.preview_key):
        raise HTTPException(403, "预览连接已失效，请重新生成预览码并扫码。")
    try:
        result = await request.app.state.planner.post(
            f"/api/route/{endpoint}", content=await request.body(), headers={"Content-Type": "application/json"}
        )
    except httpx.HTTPError:
        raise HTTPException(502, "电脑上的规划服务暂时不可用。") from None
    return Response(result.content, status_code=result.status_code, media_type="application/json")
