# Odysseia-Forum 项目方向与动态同步规范

## 1. 架构分层与三端落点

| 层级 | 载体 | 承载内容 | 同步方式 |
|---|---|---|---|
| 在线检索与管理 | Cloudflare Workers + D1 (`odysseia-index`) + Zero Trust Access (`odysseia-indexer.zhaoyuecst.us.ci`) | 轻索引 + FTS5 + `cards`/`card_versions`/`reviews`/`shortlist`/`thread_pins`/个人书单与收藏 + `sync_config`（~12 MB / 500 MB 免费上限） | 不规律低频 Cron 自动增量 + `POST /v1/sync/trigger` + `d1-seed.sql` |
| 本地全量库 | `/mnt/S770M/Derived/odysseia-v2/db/odysseia.db` | 全量 11 张业务表（含 155 万+ `thread_messages` 与定点抓取楼层） | `just import-full-archive` / `just capture-thread <id>` |
| Git 纯文本真源 | `Odysseia-Forum` (`main`, `archive/odysseia/*.json`) | 代码、规范、8 份确定性纯文本结构化 JSON 归档（~4 MB） | `just export-git-archive archive/odysseia` → `git push origin main` |
| Google Drive 全量备份 | `gd:Project-Tavern/Archive/odysseia/` | `odysseia.db` 全量库 + `d1-seed.sql` + `pure-text/` | `rclone copy` 全速直传 |

## 2. 不规律低频同步设计（零硬编码）

- **唤醒机制**：Worker Cron 每 30 分钟唤醒一次，仅读 D1 `sync_config.next_run_after_ms`；未到时间直接 0 请求退出。
- **不规律抖动**：每次实际执行完成后，按 `random(min_interval_minutes, max_interval_minutes)` 计算下次执行时间（默认 `180–420` 分钟，即每 3–7 小时随机 1 次，每天仅 3–5 次）。
- **近一周保鲜**：开启 `include_active_threads=true` 时，每次执行先调 1 次 `/guilds/{guild_id}/threads/active`，单次请求覆盖全服所有活跃论坛帖。
- **历史全量回溯**：开启 `backfill_archived=true` 时，每次轮转 `channels_per_run` 个频道（默认 2 个），按 `channels.archive_before_ts` 游标向前拉 `threads_per_channel` 条历史归档帖（默认 25 条），扫完自动标记不再重复。
- **认证双支持**：`sync_config.auth_prefix` 为 `""` 时直传 User Token，为 `"Bot"` 时自动加 `Bot ` 前缀；Token 始终通过 `wrangler secret put DISCORD_TOKEN` 加密存储，绝不入 Git。
- **图片策略**：默认 `sync_images=false`，仅记录元信息与原图链接，不下载不转存。
- **动态调参接口**：`GET /v1/sync/config` 查看当前生效参数与上次运行结果，`PUT /v1/sync/config` 热更新任意参数，`POST /v1/sync/trigger?force=1` 立即手动触发一次。
