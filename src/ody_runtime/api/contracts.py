"""Single-source OpenAPI 3.1 contract builder generated directly from ody_core pydantic DTOs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ody_core.models import (
    AuthorRecord,
    ChannelRecord,
    MediaRefreshResult,
    Principal,
    SearchQuery,
    SearchResult,
    ThreadSummary,
)
from ody_core.personal import (
    BannerItemRecord,
    BooklistItemRecord,
    BooklistRecord,
    ThreadFollowRecord,
    UserCollectionRecord,
    UserSearchPreferencesRecord,
    UserUpdatePreferenceRecord,
)


def _schemas() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for model in (
        AuthorRecord,
        ChannelRecord,
        SearchQuery,
        ThreadSummary,
        SearchResult,
        MediaRefreshResult,
        Principal,
        BooklistRecord,
        BooklistItemRecord,
        UserCollectionRecord,
        ThreadFollowRecord,
        UserSearchPreferencesRecord,
        UserUpdatePreferenceRecord,
        BannerItemRecord,
    ):
        schema = model.model_json_schema(ref_template="#/components/schemas/{model}")
        defs = schema.pop("$defs", {})
        for k, v in defs.items():
            out[k] = v
        out[model.__name__] = schema
    return out


def build_openapi_spec() -> dict[str, Any]:
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "Odysseia Indexer Read-Only API",
            "version": "2.0.0",
            "description": "Shared contract implemented identically by FastAPI and Cloudflare Worker.",
        },
        "paths": {
            "/v1/health": {
                "get": {"summary": "Health check", "responses": {"200": {"description": "OK"}}}
            },
            "/v1/auth/me": {
                "get": {
                    "summary": "Current authenticated principal",
                    "responses": {
                        "200": {
                            "description": "Principal",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/Principal"}
                                }
                            },
                        },
                        "401": {"description": "Unauthorized"},
                    },
                }
            },
            "/v1/meta/config": {
                "get": {
                    "summary": "Non-secret runtime UI/ranking/feature configuration",
                    "responses": {"200": {"description": "Runtime config"}},
                }
            },
            "/v1/meta/channels": {
                "get": {
                    "summary": "Indexed channels and available tags",
                    "responses": {
                        "200": {
                            "description": "Channel list",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "array",
                                        "items": {"$ref": "#/components/schemas/ChannelRecord"},
                                    }
                                }
                            },
                        }
                    },
                }
            },
            "/v1/meta/tags": {
                "get": {
                    "summary": "Tag counts",
                    "parameters": [
                        {"name": "channel_id", "in": "query", "schema": {"type": "string"}},
                        {"name": "limit", "in": "query", "schema": {"type": "integer", "default": 200}},
                    ],
                    "responses": {"200": {"description": "Tag list"}},
                }
            },
            "/v1/search": {
                "post": {
                    "summary": "Multi-dimensional search",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {"$ref": "#/components/schemas/SearchQuery"}
                            }
                        },
                    },
                    "responses": {
                        "200": {
                            "description": "Search result",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/SearchResult"}
                                }
                            },
                        }
                    },
                }
            },
            "/v1/threads/{thread_id}": {
                "get": {
                    "summary": "Thread metadata detail",
                    "parameters": [
                        {
                            "name": "thread_id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string"},
                        }
                    ],
                    "responses": {
                        "200": {"description": "Thread detail"},
                        "404": {"description": "Not found"},
                    },
                }
            },
            "/v1/media/refresh": {
                "post": {
                    "summary": "Singleflight cooldown-protected media URL refresh queue",
                    "responses": {"200": {"description": "Refresh outcomes"}},
                }
            },
            "/v1/booklist/list/page": {"get": {"summary": "List public/collected booklists", "responses": {"200": {"description": "OK"}}}},
            "/v1/booklist/list/my": {"get": {"summary": "List current user booklists", "responses": {"200": {"description": "OK"}}}},
            "/v1/booklist/save": {"post": {"summary": "Create booklist", "responses": {"200": {"description": "OK"}}}},
            "/v1/booklist/detail/{booklist_id}": {"get": {"summary": "Booklist detail", "responses": {"200": {"description": "OK"}}}},
            "/v1/booklist/update/{booklist_id}": {"put": {"summary": "Update booklist", "responses": {"200": {"description": "OK"}}}},
            "/v1/booklist/delete/{booklist_id}": {"delete": {"summary": "Delete booklist", "responses": {"200": {"description": "OK"}}}},
            "/v1/booklist/item/page/{booklist_id}": {"get": {"summary": "List booklist items", "responses": {"200": {"description": "OK"}}}},
            "/v1/booklist/item/save/{booklist_id}": {"post": {"summary": "Add threads to booklist", "responses": {"200": {"description": "OK"}}}},
            "/v1/booklist/item/update/{item_id}": {"patch": {"summary": "Update booklist item comment/order", "responses": {"200": {"description": "OK"}}}},
            "/v1/booklist/item/delete/{booklist_id}": {"delete": {"summary": "Remove threads from booklist", "responses": {"200": {"description": "OK"}}}},
            "/v1/collections": {
                "get": {"summary": "List collections", "responses": {"200": {"description": "OK"}}},
                "post": {"summary": "Upsert collection with optional note", "responses": {"200": {"description": "OK"}}},
            },
            "/v1/collections/{target_type}/{target_id}": {"delete": {"summary": "Remove collection", "responses": {"200": {"description": "OK"}}}},
            "/v1/follows": {
                "get": {"summary": "List followed threads", "responses": {"200": {"description": "OK"}}},
                "post": {"summary": "Follow thread", "responses": {"200": {"description": "OK"}}},
            },
            "/v1/follows/unread": {"get": {"summary": "Unread followed count", "responses": {"200": {"description": "OK"}}}},
            "/v1/follows/mark-viewed": {"post": {"summary": "Mark followed threads viewed", "responses": {"200": {"description": "OK"}}}},
            "/v1/follows/{thread_id}": {"delete": {"summary": "Unfollow thread", "responses": {"200": {"description": "OK"}}}},
            "/v1/preferences": {
                "get": {"summary": "Get user search preferences", "responses": {"200": {"description": "OK"}}},
                "put": {"summary": "Save user search preferences", "responses": {"200": {"description": "OK"}}},
            },
            "/v1/update-preferences": {"get": {"summary": "List thread update preferences", "responses": {"200": {"description": "OK"}}}},
            "/v1/update-preferences/{thread_id}": {"put": {"summary": "Save thread update preference", "responses": {"200": {"description": "OK"}}}},
            "/v1/banner/list": {"get": {"summary": "List approved banners", "responses": {"200": {"description": "OK"}}}},
            "/v1/banner/apply": {"post": {"summary": "Submit banner entry", "responses": {"200": {"description": "OK"}}}},
            "/v1/sync/config": {
                "get": {"summary": "Get runtime-tunable sync and ranking config (admin only)", "responses": {"200": {"description": "OK"}, "403": {"description": "Forbidden"}}},
                "put": {"summary": "Hot-update runtime-tunable sync and ranking config (admin only)", "responses": {"200": {"description": "OK"}, "403": {"description": "Forbidden"}}},
            },
            "/v1/sync/trigger": {
                "post": {"summary": "Trigger one scheduled sync cycle immediately (admin only)", "responses": {"200": {"description": "OK"}, "403": {"description": "Forbidden"}}},
            },
            "/v1/admin/status": {
                "get": {"summary": "Live sync health, failure count, alert and progress status (admin only)", "responses": {"200": {"description": "OK"}, "403": {"description": "Forbidden"}}},
            },
            "/v1/admin/alert/test": {
                "post": {"summary": "Send a test alert webhook notification (admin only)", "responses": {"200": {"description": "OK"}, "403": {"description": "Forbidden"}}},
            },
            "/v1/admin/banners": {
                "get": {"summary": "List all banners including pending submissions (admin only)", "responses": {"200": {"description": "OK"}, "403": {"description": "Forbidden"}}},
            },
            "/v1/admin/banners/{banner_id}": {
                "patch": {"summary": "Approve/reject banner submission (admin only)", "responses": {"200": {"description": "OK"}, "403": {"description": "Forbidden"}}},
                "delete": {"summary": "Delete banner entry (admin only)", "responses": {"200": {"description": "OK"}, "403": {"description": "Forbidden"}}},
            },
            "/v1/archive/summary": {"get": {"summary": "Archive table counts summary", "responses": {"200": {"description": "OK"}}}},
            "/v1/cards": {"get": {"summary": "List indexed card metadata", "responses": {"200": {"description": "OK"}}}},
            "/v1/reviews": {"get": {"summary": "List card review verdicts", "responses": {"200": {"description": "OK"}}}},
            "/v1/shortlist": {"get": {"summary": "List curated shortlist entries", "responses": {"200": {"description": "OK"}}}},
            "/v1/threads/{thread_id}/archive": {"get": {"summary": "Thread archive detail (card, versions, review, shortlist, pins)", "responses": {"200": {"description": "OK"}}}},
            "/v1/data/export": {"get": {"summary": "Export personal and/or index data JSON backup", "responses": {"200": {"description": "OK"}}}},
            "/v1/data/import": {"post": {"summary": "Import v1/v2/crawler JSON backup (merge/replace)", "responses": {"200": {"description": "OK"}}}},
        },
        "components": {"schemas": _schemas()},
    }


def write_openapi_spec(output_path: str | Path) -> Path:
    target = Path(output_path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(build_openapi_spec(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return target
