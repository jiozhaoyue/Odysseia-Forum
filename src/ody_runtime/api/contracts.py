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
