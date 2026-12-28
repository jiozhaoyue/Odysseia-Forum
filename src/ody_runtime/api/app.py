"""Stateless FastAPI read-only application factory (zero globals, zero Bot Gateway)."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from ody_core.models import MediaRefreshResult, SearchQuery
from ody_core.settings import AppSettings
from ody_runtime.bootstrap import (
    build_auth,
    build_search,
    build_storage,
    build_tokenizer,
)


class SingleflightMediaRefresher:
    """Coalesces concurrent refresh requests and enforces per-thread cooldown."""

    def __init__(self, cooldown_s: int = 180) -> None:
        self.cooldown_s = cooldown_s
        self._last_attempt: dict[str, float] = {}
        self._inflight: dict[str, asyncio.Task[MediaRefreshResult]] = {}

    async def refresh_one(self, thread_id: str, storage: Any) -> MediaRefreshResult:
        now = time.monotonic()
        last = self._last_attempt.get(thread_id, 0.0)
        if last and (now - last) < self.cooldown_s:
            return MediaRefreshResult(
                thread_id=thread_id,
                status="cooldown",
                detail=f"retry after {int(self.cooldown_s - (now - last))}s",
            )
        if thread_id in self._inflight:
            return await self._inflight[thread_id]

        async def _work() -> MediaRefreshResult:
            self._last_attempt[thread_id] = time.monotonic()
            rec = storage.get_thread(thread_id)
            if rec is None:
                return MediaRefreshResult(thread_id=thread_id, status="not_found")
            return MediaRefreshResult(
                thread_id=thread_id,
                thumbnail_urls=list(rec.thumbnail_urls),
                status="cached",
                detail="served from canonical storage without hitting Discord API",
            )

        task = asyncio.create_task(_work())
        self._inflight[thread_id] = task
        try:
            return await task
        finally:
            self._inflight.pop(thread_id, None)


def create_app(settings: AppSettings) -> Any:
    try:
        from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
        from fastapi.middleware.cors import CORSMiddleware
        from fastapi.staticfiles import StaticFiles
    except ImportError as exc:
        raise RuntimeError(
            "FastAPI server requires optional dependency: pip install 'odysseia-indexer[api]'"
        ) from exc

    tokenizer = build_tokenizer(settings)
    storage = build_storage(settings, read_only=True)
    search_adapter = build_search(settings, tokenizer)
    auth_provider = build_auth(settings)
    refresher = SingleflightMediaRefresher(cooldown_s=settings.media.refresh_cooldown_s)

    docs_url = "/docs" if settings.api.enable_docs else None
    redoc_url = "/redoc" if settings.api.enable_docs else None
    app = FastAPI(title="Odysseia Indexer API", version="2.0.0", docs_url=docs_url, redoc_url=redoc_url)

    app.state.settings = settings
    app.state.storage = storage
    app.state.search = search_adapter
    app.state.auth = auth_provider
    app.state.refresher = refresher

    if settings.api.cors_origins:
        allow_all = "*" in settings.api.cors_origins
        app.add_middleware(
            CORSMiddleware,
            allow_origins=["*"] if allow_all else settings.api.cors_origins,
            allow_credentials=not allow_all,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["*"],
        )

    def require_principal(request: Request) -> Any:
        principal = request.app.state.auth.authenticate(dict(request.headers), dict(request.cookies))
        if principal is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")
        return principal

    @app.get("/v1/health")
    async def health(request: Request) -> dict[str, Any]:
        return request.app.state.storage.health()

    @app.get("/v1/auth/me")
    async def auth_me(principal: Any = Depends(require_principal)) -> dict[str, Any]:
        return principal.model_dump()

    @app.get("/v1/meta/channels")
    async def meta_channels(
        request: Request,
        guild_id: str | None = Query(default=None),
        _principal: Any = Depends(require_principal),
    ) -> list[dict[str, Any]]:
        channels = request.app.state.storage.list_channels(guild_id=guild_id)
        return [c.model_dump() for c in channels]

    @app.get("/v1/meta/tags")
    async def meta_tags(
        request: Request,
        channel_id: str | None = Query(default=None),
        limit: int = Query(default=200, ge=1, le=1000),
        _principal: Any = Depends(require_principal),
    ) -> dict[str, Any]:
        return {"tags": request.app.state.storage.list_tags(channel_id=channel_id, limit=limit)}

    @app.post("/v1/search")
    async def search(
        query: SearchQuery,
        request: Request,
        _principal: Any = Depends(require_principal),
    ) -> dict[str, Any]:
        result = request.app.state.search.search(
            query,
            channel_mappings=request.app.state.settings.channel_mappings or None,
        )
        return result.model_dump()

    @app.get("/v1/threads/{thread_id}")
    async def thread_detail(
        thread_id: str,
        request: Request,
        _principal: Any = Depends(require_principal),
    ) -> dict[str, Any]:
        detail = request.app.state.search.get_detail(thread_id)
        if detail is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Thread not found")
        return detail

    @app.post("/v1/media/refresh")
    async def media_refresh(
        payload: dict[str, Any],
        request: Request,
        _principal: Any = Depends(require_principal),
    ) -> dict[str, Any]:
        ids = [str(item.get("thread_id")) for item in (payload.get("items") or []) if item.get("thread_id")]
        results = await asyncio.gather(
            *(request.app.state.refresher.refresh_one(tid, request.app.state.storage) for tid in ids[:20])
        )
        return {"results": [r.model_dump() for r in results]}

    if settings.api.static_dir:
        static_path = Path(settings.api.static_dir).expanduser().resolve()
        if static_path.is_dir():
            app.mount("/", StaticFiles(directory=str(static_path), html=True), name="web")

    return app


def create_app_from_env() -> Any:
    """Factory entrypoint for multi-worker `uvicorn --factory`."""
    from ody_core.settings import load_settings

    settings = load_settings()
    errors = settings.validate_runtime_safety()
    if errors:
        raise RuntimeError("Invalid runtime settings: " + "; ".join(errors))
    return create_app(settings)
