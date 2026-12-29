"""Layered TOML profile + file + ODY_* environment configuration with fail-closed validation."""

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ody_core.models import ChannelMappingRule


class StorageSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    adapter: str = "sqlite"
    writer_mode: Literal["inline", "daemon"] = "inline"
    writer_url: str = "http://127.0.0.1:18772"
    dsn: str = ""
    db_path: str = ""
    busy_timeout_ms: int = Field(default=10000, ge=100)
    journal_mode: Literal["WAL", "DELETE"] = "WAL"
    synchronous: Literal["NORMAL", "FULL"] = "NORMAL"


class SearchSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    adapter: str = "sqlite_fts5"


class TokenizerSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    adapter: str = "cjk_bigram"


class QueueSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    adapter: str = "sqlite_queue"
    lease_seconds: int = Field(default=90, ge=5)
    max_attempts: int = Field(default=5, ge=1)


class RateLimitSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    adapter: str = "inprocess"
    coordinator_url: str = "http://127.0.0.1:18771"
    egress_proxy_url: str = ""
    global_rps: float = Field(default=3.0, gt=0)
    bucket_rps: float = Field(default=1.5, gt=0)
    max_inflight: int = Field(default=2, ge=1)
    max_429_retries: int = Field(default=5, ge=0)
    cb_threshold: int = Field(default=5, ge=1)
    cb_cooldown_s: float = Field(default=180.0, gt=0)
    base_backoff_s: float = Field(default=1.0, gt=0)
    max_backoff_s: float = Field(default=90.0, gt=0)
    jitter_ratio: float = Field(default=0.2, ge=0, le=1.0)


class SourceSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    adapter: str = "discord_rest"
    auth_prefix: str = "Bot"
    guild_id: str = ""
    guild_ids: list[str] = Field(default_factory=list)
    channel_ids: list[str] = Field(default_factory=list)
    discord_api_base: str = "https://discord.com/api/v10"
    proxy_url: str = ""
    request_timeout_s: float = Field(default=15.0, gt=0)
    bot_token_env: str = "ODY_DISCORD_BOT_TOKEN"
    snapshot_db_path: str = ""


class RankingSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ucb_strength_weight: float = Field(default=1.0, ge=0)
    ucb_exploration_factor: float = Field(default=1.0, ge=0)
    ucb_pool_size: int = Field(default=500, ge=50, le=5000)
    default_sort_method: Literal[
        "comprehensive", "created_at", "last_active", "reaction_count", "reply_count", "updated_at"
    ] = "comprehensive"
    default_page_size: int = Field(default=24, ge=1, le=100)
    available_tags_limit: int = Field(default=100, ge=10, le=500)


class UISettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    site_title: str = ""
    default_exemption_markers: list[str] = Field(default_factory=lambda: ["禁", "🈲"])


class WorkerSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    procs: int = Field(default=1, ge=1)
    cover_procs: int = Field(default=1, ge=1)
    poll_sleep_s: float = Field(default=1.0, gt=0)
    worker_id: str = ""


class IngestSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    second_msg_only_if_rebuild: bool = True
    author_cache_ttl_h: int = Field(default=72, ge=1)
    author_negative_ttl_h: int = Field(default=24, ge=1)
    fetch_thread_members: bool = False
    active_poll_interval_m: int = Field(default=10, ge=1)
    archive_page_size: int = Field(default=100, ge=1, le=100)
    archive_page_delay_s: float = Field(default=1.2, ge=0)
    reconcile_stale_after_d: int = Field(default=14, ge=1)
    soft_delete_min_404: int = Field(default=3, ge=1)
    soft_delete_recheck_hours: int = Field(default=12, ge=1)
    keep_tags: list[str] = Field(default_factory=lambda: ["op", "pin", "bot", "linked"])
    page_budget_per_run: int = Field(default=30, ge=1, le=5000)
    bot_cmd_rps: float = Field(default=0.15, gt=0, le=1.0)
    source_mode: Literal["local-first", "remote-only", "local-only"] = "local-first"
    allow_unlisted_channels: bool = False
    fetch_pins: bool = True
    follow_linked_refs: bool = True


class MediaSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    adapter: str = "local_disk"
    cover_cache_enabled: bool = True
    cover_max_width: int = Field(default=640, ge=64)
    cover_webp_q: int = Field(default=78, ge=10, le=100)
    refresh_queue_rps: float = Field(default=0.5, gt=0)
    refresh_cooldown_s: int = Field(default=180, ge=1)
    refresh_batch_limit: int = Field(default=20, ge=1, le=50)


class AuthSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    adapter: str = "api_token"
    token_header: str = "Authorization"
    api_token_env: str = "ODY_API_TOKEN"
    allow_anonymous_loopback: bool = False


class APISettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str = "127.0.0.1"
    port: int = Field(default=8765, ge=1, le=65535)
    workers: int = Field(default=1, ge=1)
    enable_docs: bool = True
    cors_origins: list[str] = Field(default_factory=list)
    static_dir: str = ""


class SyncSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    d1_daily_write_budget: int = Field(default=70000, ge=1)
    d1_batch_rows: int = Field(default=500, ge=1)
    enabled: bool = True
    min_interval_minutes: int = Field(default=180, ge=1, le=10080)
    max_interval_minutes: int = Field(default=420, ge=1, le=10080)
    channels_per_run: int = Field(default=2, ge=1, le=50)
    threads_per_channel: int = Field(default=25, ge=1, le=100)
    include_active_threads: bool = True
    backfill_archived: bool = True
    sync_images: bool = False
    reconcile_cooldown_hours: int = Field(default=12, ge=0, le=720)
    fetch_starter_message: bool = False
    max_429_cooldown_minutes: int = Field(default=60, ge=1, le=1440)
    alert_enabled: bool = True
    alert_cooldown_minutes: int = Field(default=60, ge=1, le=1440)
    stale_alert_hours: int = Field(default=14, ge=1, le=168)
    alert_on_429: bool = False
    cloud_sync_url: str = ""
    cloud_sync_token_env: str = "ODY_CLOUD_SYNC_TOKEN"
    events_summary_max_rows: int = Field(default=5000, ge=100, le=50000)
    cron_mode: Literal["discover_enqueue", "light_index", "off"] = "discover_enqueue"


class AppSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: str = "balanced"
    data_root: str = ""
    storage: StorageSettings = Field(default_factory=StorageSettings)
    search: SearchSettings = Field(default_factory=SearchSettings)
    tokenizer: TokenizerSettings = Field(default_factory=TokenizerSettings)
    queue: QueueSettings = Field(default_factory=QueueSettings)
    ratelimit: RateLimitSettings = Field(default_factory=RateLimitSettings)
    source: SourceSettings = Field(default_factory=SourceSettings)
    ranking: RankingSettings = Field(default_factory=RankingSettings)
    ui: UISettings = Field(default_factory=UISettings)
    worker: WorkerSettings = Field(default_factory=WorkerSettings)
    ingest: IngestSettings = Field(default_factory=IngestSettings)
    media: MediaSettings = Field(default_factory=MediaSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    api: APISettings = Field(default_factory=APISettings)
    sync: SyncSettings = Field(default_factory=SyncSettings)
    channel_mappings: dict[str, list[ChannelMappingRule]] = Field(default_factory=dict)

    def validate_runtime_safety(self) -> list[str]:
        """Fail-closed safety checks for multi-process rate limiting, SQLite writes, and auth."""
        errors: list[str] = []
        if self.worker.procs > 1 and self.ratelimit.adapter == "inprocess":
            errors.append(
                "worker.procs > 1 requires a shared ratelimit.adapter "
                "(e.g. 'local_coordinator', 'http_egress_proxy', or 'redis'), not 'inprocess'."
            )
        if (
            self.storage.adapter == "sqlite"
            and self.worker.procs > 1
            and self.storage.writer_mode != "daemon"
        ):
            errors.append(
                "storage.adapter='sqlite' with worker.procs > 1 requires storage.writer_mode='daemon' "
                "to prevent SQLITE_BUSY write contention."
            )
        if self.ratelimit.adapter == "http_egress_proxy" and not self.ratelimit.egress_proxy_url.strip():
            errors.append(
                "ratelimit.adapter='http_egress_proxy' requires ratelimit.egress_proxy_url to be set."
            )
        if self.storage.adapter == "postgres" and not self.storage.dsn.strip():
            errors.append("storage.adapter='postgres' requires storage.dsn to be set.")
        if self.queue.adapter == "postgres_queue" and not self.storage.dsn.strip():
            errors.append("queue.adapter='postgres_queue' requires storage.dsn to be set.")
        if self.search.adapter == "postgres_fts" and not self.storage.dsn.strip():
            errors.append("search.adapter='postgres_fts' requires storage.dsn to be set.")
        if self.auth.adapter == "none" and self.api.host not in ("127.0.0.1", "localhost", "::1"):
            errors.append(
                "auth.adapter='none' is only allowed on loopback hosts (127.0.0.1 / localhost / ::1)."
            )
        return errors


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _coerce_env_value(raw: str) -> Any:
    stripped = raw.strip()
    if stripped.lower() in ("true", "false"):
        return stripped.lower() == "true"
    if (stripped.startswith("[") and stripped.endswith("]")) or (
        stripped.startswith("{") and stripped.endswith("}")
    ):
        try:
            return json.loads(stripped)
        except json.JSONDecodeError:
            return raw
    try:
        return int(stripped)
    except ValueError:
        pass
    try:
        return float(stripped)
    except ValueError:
        return raw


def _apply_env_overrides(data: dict[str, Any], env: dict[str, str]) -> dict[str, Any]:
    """Map `ODY_<SECTION>__<KEY>=value` and `ODY_DATA_ROOT` into nested settings dict."""
    out = dict(data)
    if env.get("ODY_DATA_ROOT"):
        out["data_root"] = env["ODY_DATA_ROOT"]
    if env.get("ODY_DB_PATH"):
        out.setdefault("storage", {})
        out["storage"] = dict(out["storage"])
        out["storage"]["db_path"] = env["ODY_DB_PATH"]
    if "ODY_DISCORD_AUTH_PREFIX" in env:
        out.setdefault("source", {})
        out["source"] = dict(out["source"])
        out["source"]["auth_prefix"] = env["ODY_DISCORD_AUTH_PREFIX"].strip()
    if env.get("ODY_DISCORD_GUILD_IDS"):
        out.setdefault("source", {})
        out["source"] = dict(out["source"])
        raw_g = _coerce_env_value(env["ODY_DISCORD_GUILD_IDS"])
        out["source"]["guild_ids"] = (
            [str(x).strip() for x in raw_g if str(x).strip()]
            if isinstance(raw_g, list)
            else [x.strip() for x in str(raw_g).split(",") if x.strip()]
        )
    if env.get("ODY_DISCORD_FORUM_CHANNEL_IDS"):
        out.setdefault("source", {})
        out["source"] = dict(out["source"])
        raw_c = _coerce_env_value(env["ODY_DISCORD_FORUM_CHANNEL_IDS"])
        out["source"]["channel_ids"] = (
            [str(x).strip() for x in raw_c if str(x).strip()]
            if isinstance(raw_c, list)
            else [x.strip() for x in str(raw_c).split(",") if x.strip()]
        )
    if env.get("ODY_CLOUD_SYNC_URL"):
        out.setdefault("sync", {})
        out["sync"] = dict(out["sync"])
        out["sync"]["cloud_sync_url"] = env["ODY_CLOUD_SYNC_URL"].strip().rstrip("/")
    if env.get("ODY_WORKER_ID"):
        out.setdefault("worker", {})
        out["worker"] = dict(out["worker"])
        out["worker"]["worker_id"] = env["ODY_WORKER_ID"].strip()
    for key, raw in env.items():
        if not key.startswith("ODY_") or "__" not in key:
            continue
        path = key[4:].lower().split("__")
        if len(path) != 2:
            continue
        section, field = path
        out.setdefault(section, {})
        if not isinstance(out[section], dict):
            out[section] = {}
        out[section] = dict(out[section])
        out[section][field] = _coerce_env_value(raw)
    return out


def load_settings(
    *,
    profile: str = "balanced",
    config_file: str | Path | None = None,
    profiles_dir: str | Path | None = None,
    env: dict[str, str] | None = None,
) -> AppSettings:
    """Load profile TOML -> optional user TOML -> ODY_* env overrides -> pydantic validation."""
    env_map = dict(os.environ) if env is None else dict(env)
    chosen_profile = env_map.get("ODY_PROFILE") or profile
    if profiles_dir is None:
        base_dir = Path(__file__).resolve().parents[2] / "config" / "profiles"
    else:
        base_dir = Path(profiles_dir)

    profile_path = base_dir / f"{chosen_profile}.toml"
    if not profile_path.is_file():
        raise FileNotFoundError(f"Profile config not found: {profile_path}")

    merged = tomllib.loads(profile_path.read_text(encoding="utf-8"))

    file_cand = config_file or env_map.get("ODY_CONFIG_FILE")
    if file_cand:
        cfg_path = Path(file_cand).expanduser()
        if not cfg_path.is_file():
            raise FileNotFoundError(f"Override config file not found: {cfg_path}")
        merged = _deep_merge(merged, tomllib.loads(cfg_path.read_text(encoding="utf-8")))

    merged = _apply_env_overrides(merged, env_map)
    return AppSettings.model_validate(merged)
