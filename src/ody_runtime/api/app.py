"""Stateless FastAPI read-only application factory (zero globals, zero Bot Gateway)."""

import asyncio
import os
import time
from pathlib import Path
from typing import Any

from ody_core.models import MediaRefreshResult, SearchQuery
from ody_core.settings import AppSettings
from ody_runtime.bootstrap import (
    build_archive_store,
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
    archive_store = build_archive_store(settings, read_only=True)
    refresher = SingleflightMediaRefresher(cooldown_s=settings.media.refresh_cooldown_s)

    docs_url = "/docs" if settings.api.enable_docs else None
    redoc_url = "/redoc" if settings.api.enable_docs else None
    app = FastAPI(title="Odysseia Indexer API", version="2.0.0", docs_url=docs_url, redoc_url=redoc_url)

    app.state.settings = settings
    app.state.storage = storage
    app.state.search = search_adapter
    app.state.auth = auth_provider
    app.state.personal = personal_store
    app.state.archive = archive_store
    app.state.refresher = refresher

    def _sync_defaults() -> dict[str, Any]:
        return {
            "auth_prefix": settings.source.auth_prefix,
            "guild_ids": [g for g in [settings.source.guild_id, *settings.source.guild_ids] if g],
            "channel_ids": list(settings.source.channel_ids),
            "min_interval_minutes": settings.sync.min_interval_minutes,
            "max_interval_minutes": settings.sync.max_interval_minutes,
            "channels_per_run": settings.sync.channels_per_run,
            "threads_per_channel": settings.sync.threads_per_channel,
            "include_active_threads": settings.sync.include_active_threads,
            "backfill_archived": settings.sync.backfill_archived,
            "sync_images": settings.sync.sync_images,
            "settings": {
                "api_base": settings.source.discord_api_base,
                "site_title": settings.ui.site_title,
                "reconcile_cooldown_hours": settings.sync.reconcile_cooldown_hours,
                "fetch_starter_message": settings.sync.fetch_starter_message,
                "max_429_cooldown_minutes": settings.sync.max_429_cooldown_minutes,
                "request_timeout_ms": int(settings.source.request_timeout_s * 1000),
                "default_sort_method": settings.ranking.default_sort_method,
                "default_page_size": settings.ranking.default_page_size,
                "ucb_strength_weight": settings.ranking.ucb_strength_weight,
                "ucb_exploration_factor": settings.ranking.ucb_exploration_factor,
                "ucb_pool_size": settings.ranking.ucb_pool_size,
                "available_tags_limit": settings.ranking.available_tags_limit,
                "refresh_cooldown_s": settings.media.refresh_cooldown_s,
                "refresh_batch_limit": settings.media.refresh_batch_limit,
                "alert_enabled": settings.sync.alert_enabled,
                "alert_cooldown_minutes": settings.sync.alert_cooldown_minutes,
                "stale_alert_hours": settings.sync.stale_alert_hours,
                "alert_on_429": settings.sync.alert_on_429,
                "default_exemption_markers": list(settings.ui.default_exemption_markers),
                "channel_mappings": {
                    k: [r.model_dump() for r in v] for k, v in settings.channel_mappings.items()
                },
            },
        }

    def _current_sync_config() -> dict[str, Any]:
        tok_ok = bool(os.environ.get(settings.source.bot_token_env, "").strip())
        if hasattr(app.state.personal, "get_sync_config"):
            return app.state.personal.get_sync_config(defaults=_sync_defaults(), token_configured=tok_ok)
        return {**_sync_defaults(), "enabled": settings.sync.enabled, "next_run_after_ms": 0, "last_run_at": None, "last_result": {}, "token_configured": tok_ok}

    if settings.api.cors_origins:
        allow_all = "*" in settings.api.cors_origins
        app.add_middleware(
            CORSMiddleware,
            allow_origins=["*"] if allow_all else settings.api.cors_origins,
            allow_credentials=not allow_all,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["*"],
        )

    def _is_admin(principal: Any) -> bool:
        return "admin" in (getattr(principal, "roles", None) or [])

    def require_principal(request: Request) -> Any:
        principal = request.app.state.auth.authenticate(dict(request.headers), dict(request.cookies))
        if principal is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")
        return principal

    auth_dep = Depends(require_principal)

    def require_admin(principal: Any = auth_dep) -> Any:
        if not _is_admin(principal):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin privilege required")
        return principal

    admin_dep = Depends(require_admin)

    @app.get("/v1/health")
    async def health(request: Request) -> dict[str, Any]:
        return request.app.state.storage.health()

    @app.get("/v1/auth/me")
    async def auth_me(principal: Any = auth_dep) -> dict[str, Any]:
        return principal.model_dump()

    @app.get("/v1/meta/config")
    async def meta_config(principal: Any = auth_dep) -> dict[str, Any]:
        cfg = _current_sync_config()
        s = cfg.get("settings") or {}
        features: dict[str, Any] = {
            "r2_enabled": settings.media.adapter == "cloudflare_r2",
            "archive_enabled": app.state.archive is not None,
        }
        if _is_admin(principal):
            features["sync_enabled"] = bool(cfg.get("enabled", True))
            features["sync_token_configured"] = bool(cfg.get("token_configured", False))
            features["alert_webhook_configured"] = bool(os.environ.get("ODY_ALERT_WEBHOOK_URL", "").strip())
            features["heartbeat_configured"] = bool(os.environ.get("ODY_HEARTBEAT_URL", "").strip())
        return {
            "site_title": s.get("site_title", settings.ui.site_title),
            "auth_mode": settings.auth.adapter,
            "adapter": settings.storage.adapter,
            "default_sort_method": s.get("default_sort_method", settings.ranking.default_sort_method),
            "default_page_size": s.get("default_page_size", settings.ranking.default_page_size),
            "default_exemption_markers": s.get("default_exemption_markers", settings.ui.default_exemption_markers),
            "ranking": {
                "ucb_strength_weight": s.get("ucb_strength_weight", settings.ranking.ucb_strength_weight),
                "ucb_exploration_factor": s.get("ucb_exploration_factor", settings.ranking.ucb_exploration_factor),
                "ucb_pool_size": s.get("ucb_pool_size", settings.ranking.ucb_pool_size),
            },
            "channel_mappings": s.get("channel_mappings", {}),
            "features": features,
        }

    @app.get("/v1/meta/guilds")
    async def meta_guilds(
        request: Request,
        _principal: Any = auth_dep,
    ) -> list[dict[str, Any]]:
        if hasattr(request.app.state.storage, "list_guilds"):
            return [g.model_dump() for g in request.app.state.storage.list_guilds()]
        return []

    def _effective_whitelist(request: Request, cfg: dict[str, Any]) -> list[str]:
        wl = [str(c) for c in (cfg.get("channel_ids") or []) if str(c).strip()]
        if wl:
            return wl
        all_channels = request.app.state.storage.list_channels()
        return [c.channel_id for c in all_channels if getattr(c, "is_whitelisted", False)]

    @app.get("/v1/meta/channels")
    async def meta_channels(
        request: Request,
        guild_id: str | None = Query(default=None),
        include_unlisted: bool = Query(default=False),
        principal: Any = auth_dep,
    ) -> list[dict[str, Any]]:
        channels = request.app.state.storage.list_channels(guild_id=guild_id)
        cfg = _current_sync_config()
        wl = _effective_whitelist(request, cfg)
        allow_unlisted = bool(include_unlisted and _is_admin(principal))
        if wl and not allow_unlisted:
            wl_set = set(wl)
            channels = [c for c in channels if c.channel_id in wl_set]
        return [c.model_dump() for c in channels]

    @app.get("/v1/meta/tags")
    async def meta_tags(
        request: Request,
        channel_id: str | None = Query(default=None),
        limit: int = Query(default=200, ge=1, le=1000),
        _principal: Any = auth_dep,
    ) -> dict[str, Any]:
        return {"tags": request.app.state.storage.list_tags(channel_id=channel_id, limit=limit)}

    @app.get("/v1/sync/config")
    async def sync_config_get(_principal: Any = admin_dep) -> dict[str, Any]:
        cfg = _current_sync_config()
        cfg["alert_webhook_configured"] = bool(os.environ.get("ODY_ALERT_WEBHOOK_URL", "").strip())
        cfg["heartbeat_configured"] = bool(os.environ.get("ODY_HEARTBEAT_URL", "").strip())
        return cfg

    @app.put("/v1/sync/config")
    async def sync_config_put(
        payload: dict[str, Any],
        request: Request,
        _principal: Any = admin_dep,
    ) -> dict[str, Any]:
        if not hasattr(request.app.state.personal, "save_sync_config"):
            raise HTTPException(
                status_code=status.HTTP_501_NOT_IMPLEMENTED,
                detail="Runtime sync_config persistence is not supported on this storage adapter",
            )
        tok_ok = bool(os.environ.get(settings.source.bot_token_env, "").strip())
        saved = request.app.state.personal.save_sync_config(
            payload, defaults=_sync_defaults(), token_configured=tok_ok
        )
        saved["alert_webhook_configured"] = bool(os.environ.get("ODY_ALERT_WEBHOOK_URL", "").strip())
        saved["heartbeat_configured"] = bool(os.environ.get("ODY_HEARTBEAT_URL", "").strip())
        return saved

    @app.post("/v1/sync/trigger")
    async def sync_trigger(_principal: Any = admin_dep) -> dict[str, Any]:
        return {
            "skipped": True,
            "reason": "stateless_api_readonly: use `just discover && just worker --drain` or CF Worker trigger",
        }

    @app.get("/v1/admin/status")
    async def admin_status(request: Request, _principal: Any = admin_dep) -> dict[str, Any]:
        cfg = _current_sync_config()
        st_health = request.app.state.storage.health()
        pending_banners = 0
        if hasattr(request.app.state.personal, "list_all_banners"):
            pending_banners = len(request.app.state.personal.list_all_banners(status_filter="pending"))
        last_res = cfg.get("last_result") if isinstance(cfg.get("last_result"), dict) else {}
        alert_state = last_res.get("alert_state") if isinstance(last_res.get("alert_state"), dict) else {}
        return {
            "healthy": not bool(alert_state.get("is_failing", False)),
            "stale": False,
            "consecutive_failures": int(alert_state.get("consecutive_failures") or 0),
            "last_success_at": alert_state.get("last_success_at"),
            "last_run_at": cfg.get("last_run_at"),
            "next_run_after_ms": int(cfg.get("next_run_after_ms") or 0),
            "last_error_summary": str(alert_state.get("last_error_summary") or ""),
            "token_configured": bool(cfg.get("token_configured", False)),
            "alert_webhook_configured": bool(os.environ.get("ODY_ALERT_WEBHOOK_URL", "").strip()),
            "heartbeat_configured": bool(os.environ.get("ODY_HEARTBEAT_URL", "").strip()),
            "progress": None,
            "counts": {
                "threads": int(st_health.get("thread_count") or 0),
                "authors": int(st_health.get("author_count") or 0),
                "pending_banners": pending_banners,
            },
            "last_result": last_res,
        }

    @app.post("/v1/admin/alert/test")
    async def admin_alert_test(_principal: Any = admin_dep) -> dict[str, Any]:
        if not os.environ.get("ODY_ALERT_WEBHOOK_URL", "").strip():
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="ODY_ALERT_WEBHOOK_URL not configured",
            )
        return {"sent": False, "reason": "webhook_dispatch_managed_by_edge_worker"}

    @app.get("/v1/admin/record-types")
    async def admin_record_types_list(
        request: Request,
        category: str | None = Query(default=None),
        _principal: Any = admin_dep,
    ) -> dict[str, Any]:
        if not hasattr(request.app.state.storage, "list_record_types"):
            return {"items": []}
        return {"items": [r.model_dump() for r in request.app.state.storage.list_record_types(category=category)]}

    @app.get("/v1/admin/crawl-events")
    async def admin_crawl_events_list(
        request: Request,
        thread_id: str | None = Query(default=None),
        type_code: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
        _principal: Any = admin_dep,
    ) -> dict[str, Any]:
        if not hasattr(request.app.state.storage, "list_crawl_events"):
            return {"items": []}
        return {
            "items": [
                e.model_dump()
                for e in request.app.state.storage.list_crawl_events(
                    thread_id=thread_id, type_code=type_code, limit=limit
                )
            ]
        }

    @app.get("/v1/admin/banners")
    async def admin_banners_list(
        request: Request,
        status_filter: str | None = Query(default=None, alias="status"),
        _principal: Any = admin_dep,
    ) -> dict[str, Any]:
        if not hasattr(request.app.state.personal, "list_all_banners"):
            return {"items": []}
        return {"items": request.app.state.personal.list_all_banners(status_filter=status_filter)}

    @app.patch("/v1/admin/banners/{banner_id}")
    async def admin_banner_update(
        banner_id: str,
        payload: dict[str, Any],
        request: Request,
        _principal: Any = admin_dep,
    ) -> dict[str, Any]:
        next_status = str(payload.get("status") or "").strip()
        if next_status not in ("approved", "rejected", "pending"):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid status")
        updated = request.app.state.personal.update_banner_status(banner_id=banner_id, status=next_status)
        if not updated:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
        return updated

    @app.delete("/v1/admin/banners/{banner_id}")
    async def admin_banner_delete(
        banner_id: str,
        request: Request,
        _principal: Any = admin_dep,
    ) -> dict[str, Any]:
        request.app.state.personal.delete_banner(banner_id=banner_id)
        return {"ok": True, "banner_id": banner_id}

    @app.get("/v1/archive/summary")
    async def archive_summary(request: Request, _principal: Any = auth_dep) -> dict[str, int]:
        if request.app.state.archive is None:
            return {"threads": 0, "cards": 0, "card_versions": 0, "reviews": 0, "shortlist": 0, "pins": 0}
        return request.app.state.archive.api_summary()

    @app.get("/v1/cards")
    async def archive_cards(
        request: Request,
        status_filter: str | None = Query(default=None, alias="status"),
        q: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        _principal: Any = auth_dep,
    ) -> dict[str, Any]:
        if request.app.state.archive is None:
            return {"items": [], "total": 0, "limit": limit, "offset": offset}
        return request.app.state.archive.list_cards(status=status_filter, q=q, limit=limit, offset=offset)

    @app.get("/v1/reviews")
    async def archive_reviews(
        request: Request,
        lane: str | None = Query(default=None),
        verdict: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        _principal: Any = auth_dep,
    ) -> dict[str, Any]:
        if request.app.state.archive is None:
            return {"items": [], "total": 0, "limit": limit, "offset": offset}
        return request.app.state.archive.list_reviews(lane=lane, verdict=verdict, limit=limit, offset=offset)

    @app.get("/v1/shortlist")
    async def archive_shortlist(
        request: Request,
        lane: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        _principal: Any = auth_dep,
    ) -> dict[str, Any]:
        if request.app.state.archive is None:
            return {"items": [], "total": 0, "limit": limit, "offset": offset}
        return request.app.state.archive.list_shortlist(lane=lane, limit=limit, offset=offset)

    @app.get("/v1/threads/{thread_id}/archive")
    async def thread_archive(
        thread_id: str,
        request: Request,
        _principal: Any = auth_dep,
    ) -> dict[str, Any]:
        if request.app.state.archive is None:
            return {"thread_id": thread_id, "card": None, "card_versions": [], "review": None, "shortlist": [], "pins": []}
        return request.app.state.archive.get_thread_archive(thread_id)

    @app.post("/v1/search")
    async def search(
        query: SearchQuery,
        request: Request,
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        cfg = _current_sync_config()
        s = cfg.get("settings") or {}
        wl = _effective_whitelist(request, cfg)
        allow_unlisted = bool(query.include_unlisted and _is_admin(principal))
        effective_query = query
        if wl and not allow_unlisted:
            wl_set = set(wl)
            if query.channel_ids:
                filtered_cids = [c for c in query.channel_ids if c in wl_set]
                effective_query = query.model_copy(update={"channel_ids": filtered_cids or ["__empty_whitelist__"]})
            else:
                effective_query = query.model_copy(update={"channel_ids": wl})
        result = request.app.state.search.search(
            effective_query,
            channel_mappings=request.app.state.settings.channel_mappings or None,
            exploration_factor=float(s.get("ucb_exploration_factor", settings.ranking.ucb_exploration_factor)),
            strength_weight=float(s.get("ucb_strength_weight", settings.ranking.ucb_strength_weight)),
            ucb_pool_size=int(s.get("ucb_pool_size", settings.ranking.ucb_pool_size)),
            available_tags_limit=int(s.get("available_tags_limit", settings.ranking.available_tags_limit)),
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
        cfg = _current_sync_config()
        s = cfg.get("settings") or {}
        batch_limit = int(s.get("refresh_batch_limit", settings.media.refresh_batch_limit))
        request.app.state.refresher.cooldown_s = int(s.get("refresh_cooldown_s", settings.media.refresh_cooldown_s))
        ids = [str(item.get("thread_id")) for item in (payload.get("items") or []) if item.get("thread_id")]
        results = await asyncio.gather(
            *(request.app.state.refresher.refresh_one(tid, request.app.state.storage) for tid in ids[:batch_limit])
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
        banner_status = "approved" if _is_admin(principal) else "pending"
        return request.app.state.personal.add_banner(
            thread_id=tid,
            cover_image_url=cover,
            target_scope=str(payload.get("target_scope") or "global"),
            applicant_id=principal.subject,
            title=str(payload.get("title") or ""),
            status=banner_status,
        )

    # --- Full-Site Export / Import (original v1 + crawler + v2 compatible) ---
    @app.get("/v1/data/export")
    async def data_export(
        request: Request,
        scope: str = Query(default="personal"),
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        if scope in ("all", "index", "banners") and not _is_admin(principal):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin privilege required")
        exported = request.app.state.personal.export_data(user_id=principal.subject, scope=scope)
        if not _is_admin(principal) and isinstance(exported.get("data"), dict):
            exported["data"].pop("sync_config", None)
            exported["data"].pop("banners", None)
        return exported

    @app.post("/v1/data/import")
    async def data_import(
        payload: dict[str, Any],
        request: Request,
        mode: str = Query(default="merge"),
        remap_owner: bool = Query(default=True),
        principal: Any = auth_dep,
    ) -> dict[str, Any]:
        data_obj = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        has_admin_sections = bool(
            data_obj.get("sync_config")
            or data_obj.get("banners")
            or data_obj.get("banner_items")
            or data_obj.get("banner_carousel")
        )
        if has_admin_sections and not _is_admin(principal):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Admin privilege required to import sync_config or banners",
            )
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
