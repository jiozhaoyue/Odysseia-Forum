"""Stateless FastAPI read-only application factory (zero globals, zero Bot Gateway)."""

import asyncio
import time
from pathlib import Path
from typing import Any

from ody_core.models import MediaRefreshResult, SearchQuery
from ody_core.settings import AppSettings
from ody_runtime.bootstrap import (
    build_auth,
    build_personal_store,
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
    personal_store = build_personal_store(settings)
    refresher = SingleflightMediaRefresher(cooldown_s=settings.media.refresh_cooldown_s)

    docs_url = "/docs" if settings.api.enable_docs else None
    redoc_url = "/redoc" if settings.api.enable_docs else None
    app = FastAPI(title="Odysseia Indexer API", version="2.0.0", docs_url=docs_url, redoc_url=redoc_url)

    app.state.settings = settings
    app.state.storage = storage
    app.state.search = search_adapter
    app.state.auth = auth_provider
    app.state.personal = personal_store
    app.state.refresher = refresher

    if settings.api.cors_origins:
        allow_all = "*" in settings.api.cors_origins
        app.add_middleware(
            CORSMiddleware,
            allow_origins=["*"] if allow_all else settings.api.cors_origins,
            allow_credentials=not allow_all,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["*"],
        )

    def require_principal(request: Request) -> Any:
        principal = request.app.state.auth.authenticate(dict(request.headers), dict(request.cookies))
        if principal is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")
        return principal

    auth_dep = Depends(require_principal)

    @app.get("/v1/health")
    async def health(request: Request) -> dict[str, Any]:
        return request.app.state.storage.health()

    @app.get("/v1/auth/me")
    async def auth_me(principal: Any = auth_dep) -> dict[str, Any]:
        return principal.model_dump()

    @app.get("/v1/meta/channels")
    async def meta_channels(
        request: Request,
        guild_id: str | None = Query(default=None),
        _principal: Any = auth_dep,
    ) -> list[dict[str, Any]]:
        channels = request.app.state.storage.list_channels(guild_id=guild_id)
        return [c.model_dump() for c in channels]

    @app.get("/v1/meta/tags")
    async def meta_tags(
        request: Request,
        channel_id: str | None = Query(default=None),
        limit: int = Query(default=200, ge=1, le=1000),
        _principal: Any = auth_dep,
    ) -> dict[str, Any]:
        return {"tags": request.app.state.storage.list_tags(channel_id=channel_id, limit=limit)}

    @app.post("/v1/search")
    async def search(
        query: SearchQuery,
        request: Request,
        _principal: Any = auth_dep,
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
        _principal: Any = auth_dep,
    ) -> dict[str, Any]:
        detail = request.app.state.search.get_detail(thread_id)
        if detail is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Thread not found")
        return detail

    @app.post("/v1/media/refresh")
    async def media_refresh(
        payload: dict[str, Any],
        request: Request,
        _principal: Any = auth_dep,
    ) -> dict[str, Any]:
        ids = [str(item.get("thread_id")) for item in (payload.get("items") or []) if item.get("thread_id")]
        results = await asyncio.gather(
            *(request.app.state.refresher.refresh_one(tid, request.app.state.storage) for tid in ids[:20])
        )
        return {"results": [r.model_dump() for r in results]}

    # --- Booklists (compatible with original /v1/booklist/* routes) ---
    @app.get("/v1/booklist/list/page")
    async def booklist_list_public(
        request: Request,
        keywords: str | None = Query(default=None),
        included_thread_id: str | None = Query(default=None),
        search_by_collect: bool = Query(default=False),
        sort_method: int = Query(default=4),
        sort_order: str = Query(default="desc"),
        limit: int = Query(default=50, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        return request.app.state.personal.list_booklists(
            user_id=principal.subject,
            only_public=not search_by_collect,
            search_by_collect=search_by_collect,
            keywords=keywords,
            included_thread_id=included_thread_id,
            sort_method=sort_method,
            sort_order=sort_order,
            limit=limit,
            offset=offset,
        )

    @app.get("/v1/booklist/list/my")
    async def booklist_list_my(
        request: Request,
        keywords: str | None = Query(default=None),
        included_thread_id: str | None = Query(default=None),
        sort_method: int = Query(default=5),
        sort_order: str = Query(default="desc"),
        limit: int = Query(default=50, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        return request.app.state.personal.list_booklists(
            user_id=principal.subject,
            only_mine=True,
            keywords=keywords,
            included_thread_id=included_thread_id,
            sort_method=sort_method,
            sort_order=sort_order,
            limit=limit,
            offset=offset,
        )

    @app.post("/v1/booklist/save")
    async def booklist_create(
        payload: dict[str, Any],
        request: Request,
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        title = str(payload.get("title") or "").strip()
        if not title:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="title is required")
        return request.app.state.personal.create_booklist(
            owner_id=principal.subject,
            title=title,
            description=payload.get("description"),
            cover_image_url=payload.get("cover_image_url"),
            is_public=bool(payload.get("is_public", False)),
            display_type=int(payload.get("display_type") or 1),
        )

    @app.get("/v1/booklist/detail/{booklist_id}")
    async def booklist_detail(
        booklist_id: str,
        request: Request,
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        bl = request.app.state.personal.get_booklist(booklist_id, user_id=principal.subject, increment_view=True)
        if not bl:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booklist not found")
        return bl

    @app.put("/v1/booklist/update/{booklist_id}")
    async def booklist_update(
        booklist_id: str,
        payload: dict[str, Any],
        request: Request,
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        bl = request.app.state.personal.update_booklist(booklist_id, owner_id=principal.subject, updates=payload)
        if not bl:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booklist not found or forbidden")
        return bl

    @app.delete("/v1/booklist/delete/{booklist_id}")
    async def booklist_delete(
        booklist_id: str,
        request: Request,
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        ok = request.app.state.personal.delete_booklist(booklist_id, owner_id=principal.subject)
        if not ok:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booklist not found or forbidden")
        return {"ok": True}

    @app.get("/v1/booklist/item/page/{booklist_id}")
    async def booklist_items_list(
        booklist_id: str,
        request: Request,
        limit: int = Query(default=50, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        data = request.app.state.personal.get_booklist_items(
            booklist_id, user_id=principal.subject, limit=limit, offset=offset
        )
        if data is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booklist not found")
        return data

    @app.post("/v1/booklist/item/save/{booklist_id}")
    async def booklist_items_add(
        booklist_id: str,
        payload: dict[str, Any],
        request: Request,
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        items = payload.get("items") or []
        res = request.app.state.personal.add_booklist_items(booklist_id, owner_id=principal.subject, items=items)
        if res is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booklist not found or forbidden")
        return {"ok": True, **res}

    @app.patch("/v1/booklist/item/update/{item_id}")
    async def booklist_item_update(
        item_id: str,
        payload: dict[str, Any],
        request: Request,
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        res = request.app.state.personal.update_booklist_item(
            item_id,
            owner_id=principal.subject,
            comment=payload.get("comment"),
            display_order=payload.get("display_order"),
        )
        if res is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booklist item not found or forbidden")
        return res

    @app.delete("/v1/booklist/item/delete/{booklist_id}")
    async def booklist_items_delete(
        booklist_id: str,
        payload: dict[str, Any],
        request: Request,
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        thread_ids = [str(x) for x in (payload.get("thread_ids") or [])]
        removed = request.app.state.personal.remove_booklist_items(
            booklist_id, owner_id=principal.subject, thread_ids=thread_ids
        )
        if removed is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Booklist not found or forbidden")
        return {"ok": True, "removed": removed}

    # --- Collections ---
    @app.get("/v1/collections")
    async def collections_list(
        request: Request,
        target_type: int | None = Query(default=None),
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        items = request.app.state.personal.list_collections(user_id=principal.subject, target_type=target_type)
        return {"items": items, "total": len(items)}

    @app.post("/v1/collections")
    async def collections_upsert(
        payload: dict[str, Any],
        request: Request,
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        tid = str(payload.get("target_id") or "").strip()
        if not tid:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="target_id is required")
        return request.app.state.personal.upsert_collection(
            user_id=principal.subject,
            target_type=int(payload.get("target_type") or 1),
            target_id=tid,
            note=payload.get("note"),
        )

    @app.delete("/v1/collections/{target_type}/{target_id}")
    async def collections_remove(
        target_type: int,
        target_id: str,
        request: Request,
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        ok = request.app.state.personal.remove_collection(
            user_id=principal.subject, target_type=target_type, target_id=target_id
        )
        return {"ok": ok}

    # --- Follows ---
    @app.get("/v1/follows")
    async def follows_list(
        request: Request,
        limit: int = Query(default=1000, ge=1, le=10000),
        offset: int = Query(default=0, ge=0),
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        return request.app.state.personal.list_follows(user_id=principal.subject, limit=limit, offset=offset)

    @app.get("/v1/follows/unread")
    async def follows_unread(
        request: Request,
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        return {"unread_count": request.app.state.personal.unread_follow_count(user_id=principal.subject)}

    @app.post("/v1/follows")
    async def follows_add(
        payload: dict[str, Any],
        request: Request,
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        tid = str(payload.get("thread_id") or "").strip()
        if not tid:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="thread_id is required")
        return request.app.state.personal.add_follow(user_id=principal.subject, thread_id=tid)

    @app.post("/v1/follows/mark-viewed")
    async def follows_mark_viewed(
        request: Request,
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        return {"ok": True, "updated": request.app.state.personal.mark_follows_viewed(user_id=principal.subject)}

    @app.delete("/v1/follows/{thread_id}")
    async def follows_remove(
        thread_id: str,
        request: Request,
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        ok = request.app.state.personal.remove_follow(user_id=principal.subject, thread_id=thread_id)
        return {"ok": ok}

    # --- Preferences ---
    @app.get("/v1/preferences")
    async def preferences_get(
        request: Request,
        guild_id: str = Query(default="0"),
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        return request.app.state.personal.get_preferences(user_id=principal.subject, guild_id=guild_id)

    @app.put("/v1/preferences")
    async def preferences_put(
        payload: dict[str, Any],
        request: Request,
        guild_id: str = Query(default="0"),
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        return request.app.state.personal.save_preferences(
            user_id=principal.subject, guild_id=guild_id, data=payload
        )

    @app.get("/v1/update-preferences")
    async def update_preferences_list(
        request: Request,
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        return {"items": request.app.state.personal.list_update_preferences(user_id=principal.subject)}

    @app.put("/v1/update-preferences/{thread_id}")
    async def update_preferences_save(
        thread_id: str,
        payload: dict[str, Any],
        request: Request,
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        return request.app.state.personal.save_update_preference(
            user_id=principal.subject,
            thread_id=thread_id,
            auto_sync=bool(payload.get("auto_sync", False)),
            no_remind=bool(payload.get("no_remind", False)),
        )

    # --- Banners ---
    @app.get("/v1/banner/list")
    async def banner_list(
        request: Request,
        scope: str | None = Query(default=None),
        _principal: Any = auth_dep,
    ) -> dict[str, Any]:
        return {"items": request.app.state.personal.list_banners(scope=scope)}

    @app.post("/v1/banner/apply")
    async def banner_apply(
        payload: dict[str, Any],
        request: Request,
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        tid = str(payload.get("thread_id") or "").strip()
        cover = str(payload.get("cover_image_url") or "").strip()
        if not tid or not cover:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="thread_id and cover_image_url required")
        return request.app.state.personal.add_banner(
            thread_id=tid,
            cover_image_url=cover,
            target_scope=str(payload.get("target_scope") or "global"),
            applicant_id=principal.subject,
            title=str(payload.get("title") or ""),
            status="approved",
        )

    # --- Full-Site Export / Import (original v1 + crawler + v2 compatible) ---
    @app.get("/v1/data/export")
    async def data_export(
        request: Request,
        scope: str = Query(default="personal"),
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        return request.app.state.personal.export_data(user_id=principal.subject, scope=scope)

    @app.post("/v1/data/import")
    async def data_import(
        payload: dict[str, Any],
        request: Request,
        mode: str = Query(default="merge"),
        remap_owner: bool = Query(default=True),
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        effective_mode = "replace" if mode == "replace" else "merge"
        counts = request.app.state.personal.import_data(
            payload, user_id=principal.subject, mode=effective_mode, remap_owner=remap_owner
        )
        return {"ok": True, "mode": effective_mode, "counts": counts}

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
