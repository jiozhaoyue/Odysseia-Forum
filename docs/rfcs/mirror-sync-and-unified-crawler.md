# Unified Op/Pin Crawler, Event Whitelist & Bidirectional Cloud-Local Mirror Sync

- **Status**: Accepted（2026-12-29 用户全量拍板确认）
- **Scope**: `src/ody_core/`、`src/ody_adapters/`、`src/ody_runtime/`、`edge/cf_worker/`、`webpage/`、`contracts/`、`config/profiles/`、`deploy/`
- **Related**: [headless-indexer-architecture.md](headless-indexer-architecture.md)、[../operations-and-rbac.md](../operations-and-rbac.md)

---

## 1. 现状实测取证与核心差距

| 维度 | 实测事实（2026-12-29） | 存在问题 |
|---|---|---|
| 线上部署 | `https://odysseia-indexer.zhaoyuecst.us.ci` 已上线（Worker `e9be67aa-a6de-44c7-84b3-fe8ace96f6f8`），CF Access 拦截返回 `302` | Secret 仅 `DISCORD_TOKEN`；无 `SYNC_SERVICE_TOKEN` / `ALERT_WEBHOOK_URL` / `HEARTBEAT_URL` |
| 远端 D1 `sync_config` | `enabled=1`, `auth_prefix=""`, 2 服 / 16 频道白名单, `180–420` 分钟随机抖动, `channels_per_run=2`, `threads_per_channel=25`, `include_active_threads=1`, `backfill_archived=1`, `sync_images=0`, `settings_json="{}"` | 实际仅在跑 `threads` 列表轻索引；`fetch_starter_message=false`，不抓楼主后续楼层、不抓 `/pins`、不记录机器人保护状态 |
| 远端 D1 数据 | `threads=823`（含被剔除 12 频道旧帖 `49` 条，全 `is_deleted=0`）、`authors=602`、`channels=28`、`thread_pins=1805`、`thread_tags=2171` | `/v1/meta/channels` 与 `/v1/search` 未按白名单过滤，前端侧边栏仍暴露全部 28 个频道 |
| 频道分组与前端风格 | 原上游 `027c3ec` `AppSidebar.vue` 按「分类 → 频道」分组呈现；现 `channels` 表缺 `guild_name`/`parent_id`/`category_name`/`position` | 分服下同名频道（`✨丨轻前端•美化`、`📄丨纯文字`、`🛠️丨重前端•独立前端`）平铺无法区分 |
| 本地全量库 | `/mnt/S770M/Derived/odysseia-v2/db/odysseia.db`（`686 MB`）停留在 `658` 帖、`468` 作者、`1,549,246` 条消息 | 无双向同步；本机无 `odysseia` `systemd --user` 服务或定时器；本机无 `ODY_DISCORD_*` / `ODY_CF_*` 环境变量 |
| User Token 端点陷阱 | Bocchi 原爬虫实测：`/channels/{tid}/messages/{mid}` 与 `/guilds/{gid}/messages/search` 对 User Token 恒返回 `403` | `src/ody_adapters/source/discord_rest.py:245` 与 `edge/cf_worker/src/sync.js:413` 仍直接调 `/channels/{tid}/messages/{tid}` |
| 结构化记录与保护 | 旧库 `crawl_jobs.last_error` 与 `crawl_run_log.message` 为自由文本（如 `没有返回版本下拉框`、`命令提交失败 HTTP 403 HTTP 403`、`达到 max_pages=3 上限，未确认到顶`） | 无机器可读事件类型白名单 `record_types`，未按类型结构化记录机器人保护/额度/403/跳过/本地命中 |
| 硬编码残留 | `edge/cf_worker/src/index.js:183` 硬编码 `https://discord.com/api/v10/...`；`BannerCarousel.vue:36,115`、`config.js:4`、`SyncConfigModal.vue:114,291-292` 残留 `Odysseia 索引站` / API URL 默认字面量；`deploy/cloudflare/README.md:27-31` 残留 `/mnt/S770M`；`crawl_worker.py:23` 使用 `socket.gethostname()` | 前端标题/条目、设备路径与 Worker 标识需彻底去硬编码并保持无状态 |

---

## 2. Bocchi 原爬虫实测经验对照

数据真源：本地 `odysseia.db` 及 `/mnt/S770M/Derived/Bocchi_the_Rock/analysis/community/overview/`。

- **消息标签分布（1,549,246 条）**：
  - `other`：`1,327,008`（`85.6%`，普通水楼回复，默认不落库可省 ~85% 体积与写入压力）
  - `op`：`156,990`（楼主全部楼层，含首楼）
  - `bot`：`63,965`（机器人消息、保护面板、更新通知）
  - `pin`：`941`（标注消息）
  - `linked`：`342`（楼主/标注/机器人顺链引用的消息）
- **Discord User Token 权限边界**：
  - 可用：`/channels/{tid}/messages` 翻页（含 `before`/`after`/`around`）、`/channels/{tid}/pins`、`/channels/{cid}/threads/search?archived=false`、`/channels/{cid}/threads/archived/public`、`/guilds/{gid}`、`/guilds/{gid}/channels`、`/channels/{cid}`。
  - 禁用（`403`）：`/guilds/{gid}/threads/active`（`code 20002`）、`/channels/{tid}/messages/{mid}`、`/guilds/{gid}/messages/search`。
- **实测速率边界**：
  - **只读 REST 抓取**：必须按 **per-channel bucket** 分桶限流（禁把频道 ID 抹掉共用单桶），叠加全局总闸与动态 `X-RateLimit-Remaining` / `X-RateLimit-Reset-After` / `429 Retry-After`。历史实测 `4.2 req/s` 稳定、总闸约 `~8 req/s`。
  - **Odysseia-Protect 机器人交互（`/下载`）**：独立极低速通道。历史实测默认 `workers=3`、`min_delay=0.8s`、峰值 `15 RPM (0.25 QPS)`、平均活跃 `3.98 RPM (0.07 QPS)`、中位间隔 `11.76s`；遇「已达上限」立即全局熔断停机；`--probe-only` 只读下拉菜单 0 额度消耗；遇 `HTTP 403` 永久标记 `forbidden` 跳过。
- **历史 `cards_bot` 真实状态统计（660 条）**：
  - 无错误完成 `133`；`没有返回版本下拉框` `335`；`只读面板，未提交版本选择` `129`；`版本已选，但没有拿到直链` `23`；`命令提交失败` `19`；`forbidden (HTTP 403)` `13`；`机器人没有登记这帖的可下载资源` `8`。

---

## 3. 目标架构：零硬编码、无状态、云-本地双向轻索引协同

### 3.1 分层与职责边界（云端保持轻索引）

| 层级 | 载体 | 承载数据 | 严禁承载 |
|---|---|---|---|
| **唯一统一爬虫 Worker** | `odysseia` Python CLI/进程（可运行于任意设备/容器/VPS，零设备硬编码） | 限流桶、白名单真频道树拉取、`op+pin+bot+linked` 定向全量、顺链 `?around=`、机器人保护探测、白名单事件自动登记与写入、本地↔云双向索引同步 | 禁止绑死特定主机名/绝对路径/IP |
| **本地镜像全量仓** | `$ODY_DATA_ROOT/db/odysseia.db`（环境变量外置，不硬编码盘符） | 全部索引表 + `thread_messages`（`op`/`pin`/`bot`/`linked` 全量，可选 `other`）+ `thread_pins` + `record_types` + `crawl_events` + `crawl_jobs` + `thread_crawl_index` + `cards`/`reviews`/`shortlist` | 禁止提交数据库/大附件/Token 到 Git |
| **云端轻索引与协调层** | Cloudflare Worker + D1（保持数十 MB 量级） | 轻索引（`channels`/`guilds`/`authors`/`threads`/`thread_tags`/`thread_pins`/archive 摘要/个人数据）+ `thread_crawl_index`（仅覆盖水位与保护标记）+ `record_types` + 有界滚动 `crawl_events_summary`（默认上限 5000 条）+ `crawl_tasks` 租约队列 | **严禁写入 `thread_messages` 正文楼层与大附件** |

### 3.2 「尽量先拉本机，再去 Discord」执行优先级

任意任务与同步周期统一遵循三级短路：

1. **本地镜像命中短路**：查询本地 `odysseia.db` 的 `thread_crawl_index`（`last_seen_msg_id`、`access_state`、`coverage_level`）：
   - 若 `access_state ∈ {forbidden_403, deleted_404}` → 直接跳过，记 `ACCESS_SKIPPED_CACHED`；
   - 若目标帖 `last_message_id_remote <= last_seen_msg_id` 且已达目标口径（`op_pin_full`）→ **0 请求跳过**，记 `SYNC_LOCAL_HIT`；
   - 若本地已有旧水位但远端 `last_message_id` 前进 → **只用 `after=<last_seen_msg_id>` 拉新增楼层**，不重扫历史。
2. **云端覆盖索引查询（跨设备/云 Cron）**：云端 Worker 与其他节点在调用 Discord 单帖接口前，先查 D1 `thread_crawl_index`（或调 `POST /v1/sync/mirror/coverage-check`）：
   - 已被任意本地镜像节点覆盖且水位未落后者 → **云端 0 额外请求跳过**，记 `SYNC_LOCAL_HIT`；
   - 云端仅发现未覆盖新帖/新回复时，只利用列表响应自带的 `first_messages`/`authors` 补齐轻索引元数据（0 额外单帖请求），并向 `crawl_tasks` 入队 `targeted_op_pin` 交给统一 Worker 进程拉取 `op`/`pin`/`bot`/`linked` 落本机。
3. **最终回源 Discord**：仅对缺失或水位落后且未被 403/保护阻断的目标，经按频道分桶限流器回源官方 Discord REST API，且 User Token 一律使用 `?around={tid}&limit=1`（严禁调 `/messages/{mid}`）。

### 3.3 无状态与零设备硬编码

- Worker 标识：`ODY_WORKER_ID` 优先，缺省生成 `worker-<random-uuid8>`（不再默认写死主机名）。
- 数据根目录：`ODY_DATA_ROOT` / `ODY_DB_PATH`（默认 `~/.local/share/odysseia-data`），文档与模板内不再写死个人盘符。
- 远端同步端点：`ODY_CLOUD_SYNC_URL`、`ODY_CLOUD_SYNC_TOKEN`（环境变量注入，鉴权兼容 `ADMIN_API_TOKEN` 或独立 `SYNC_SERVICE_TOKEN`）。
- 任意新设备只要注入上述环境变量并执行 `odysseia mirror-sync && odysseia worker --mode op-pin`，即可无状态加入协作网络。

---

## 4. 真频道树、严格白名单与原上游风格前端

### 4.1 频道与服务器元数据扩表（向后兼容）

- 新增可选表 `guilds(guild_id PK, name, icon_url, updated_at)`；
- `channels` 增量补列（`ALTER TABLE` 兼容旧库）：
  - `guild_name TEXT NOT NULL DEFAULT ''`
  - `parent_id TEXT`
  - `category_name TEXT NOT NULL DEFAULT ''`
  - `position INTEGER NOT NULL DEFAULT 0`
  - `is_whitelisted INTEGER NOT NULL DEFAULT 0`（动态对齐 `sync_config.channel_ids`）
- 数据来源：统一 Worker / 云端同步调用 `GET /guilds/{gid}` 与 `GET /guilds/{gid}/channels` 一次拉全真实服务器名、分类渠道（`type=4`）及所有论坛频道的 `parent_id`/`category_name`/`position`/`available_tags`。

### 4.2 严格白名单过滤

- `GET /v1/meta/channels`：默认仅返回 `sync_config.channel_ids` 内的真实频道（管理员可显式传 `?include_unlisted=1` 查看库内全量以便编辑白名单）。
- `POST /v1/search`：当 `sync_config.channel_ids` 非空且未显式传 `include_unlisted=true`（仅管理员）时，强制追加 `t.channel_id IN (<whitelist>)`，保证非白名单旧帖绝不出现在前端展示与统计中；可选将既有 49 条被剔除频道旧帖软标记 `is_deleted=1`。

### 4.3 原上游 `027c3ec` 风格与零硬编码前端

- `AppSidebar.vue` 回归原上游 `027c3ec` 分组视觉结构：**服务器图标/名称 → 真实分类标题（`category_name`） → 频道按钮（`# name` + 计数）**；数据 100% 来自 `/v1/meta/channels`，无任何静态数组或频道硬编码。
- 移除 `BannerCarousel.vue`、`config.js`、`SyncConfigModal.vue`、`index.html`、`edge/cf_worker/src/index.js:183` 中的硬编码站点名/API URL 字面量：站点标题完全由 `/v1/meta/config` 的 `site_title` 下发（加载前为空或中性占位，绝不写死特定社区名），`edge/cf_worker/src/index.js` 成员查询改用 `runtimeCfg.settings.api_base`。
- `SyncConfigModal.vue` 白名单区域基于真频道树（支持 `include_unlisted=1`）提供勾选开关 + 保留 ID 输入兼容，告别背诵频道 ID。

---

## 5. 格式化记录类型白名单（`record_types`）与事件表

### 5.1 表结构

```sql
CREATE TABLE IF NOT EXISTS record_types (
    code TEXT PRIMARY KEY,
    category TEXT NOT NULL,          -- access | protection | crawl | sync | network | system
    label_zh TEXT NOT NULL,
    label_en TEXT NOT NULL,
    severity TEXT NOT NULL,          -- info | warn | error | critical
    retryable INTEGER NOT NULL DEFAULT 0,
    description TEXT NOT NULL DEFAULT '',
    schema_hint_json TEXT NOT NULL DEFAULT '{}',
    auto_registered INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS crawl_events (
    event_id TEXT PRIMARY KEY,
    ts_iso TEXT NOT NULL,
    run_id TEXT NOT NULL,
    worker_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    entity_type TEXT NOT NULL,       -- guild | channel | thread | message | bot_cmd | sync
    target_id TEXT NOT NULL,
    guild_id TEXT NOT NULL DEFAULT '',
    channel_id TEXT NOT NULL DEFAULT '',
    type_code TEXT NOT NULL,         -- 外键语义指向 record_types.code
    status TEXT NOT NULL,            -- ok | skip | partial | blocked | error | retry | done
    http_status INTEGER,
    retry_after_s REAL,
    duration_ms INTEGER,
    counts_json TEXT NOT NULL DEFAULT '{}',
    detail_json TEXT NOT NULL DEFAULT '{}',
    message TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS thread_crawl_index (
    thread_id TEXT PRIMARY KEY,
    guild_id TEXT NOT NULL DEFAULT '',
    channel_id TEXT NOT NULL DEFAULT '',
    coverage_level TEXT NOT NULL DEFAULT 'none',   -- none | meta | op_pin_partial | op_pin_full | full
    last_seen_msg_id TEXT NOT NULL DEFAULT '',
    last_message_id_remote TEXT NOT NULL DEFAULT '',
    op_count INTEGER NOT NULL DEFAULT 0,
    pin_count INTEGER NOT NULL DEFAULT 0,
    bot_count INTEGER NOT NULL DEFAULT 0,
    linked_count INTEGER NOT NULL DEFAULT 0,
    other_skipped INTEGER NOT NULL DEFAULT 0,
    access_state TEXT NOT NULL DEFAULT 'ok',       -- ok | forbidden_403 | deleted_404 | quota_paused
    protection_flags_json TEXT NOT NULL DEFAULT '[]',
    last_event_code TEXT NOT NULL DEFAULT '',
    source_node TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS crawl_tasks (
    task_id TEXT PRIMARY KEY,
    dedupe_key TEXT UNIQUE NOT NULL,
    task_kind TEXT NOT NULL,         -- targeted_op_pin | discover_channel | refresh_pins
    thread_id TEXT NOT NULL DEFAULT '',
    channel_id TEXT NOT NULL DEFAULT '',
    guild_id TEXT NOT NULL DEFAULT '',
    priority INTEGER NOT NULL DEFAULT 5,
    status TEXT NOT NULL DEFAULT 'pending', -- pending | leased | done | blocked | dead
    attempts INTEGER NOT NULL DEFAULT 0,
    run_after_ms INTEGER NOT NULL DEFAULT 0,
    lease_owner TEXT,
    lease_until_ms INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
```

### 5.2 「白名单没有就去加，然后记」硬约束

所有写入统一经 `record_event(type_code, ...)`：

1. 规范化 `type_code`（大写蛇形 `[A-Z0-9_]+`）；
2. 若不在 `record_types` 中，**先原子写入 `record_types`（`auto_registered=1`，`category` 按传入或 `system`，`label_zh`/`label_en`/`description` 落明文语义），并记录一条 `RECORD_TYPE_AUTO_ADDED` 事件**；
3. 再校验必填字段并写入 `crawl_events`；若涉及保护/权限/覆盖水位变化，同事务更新 `thread_crawl_index`。

### 5.3 初始预置白名单类型

| 类别 | `code` | 含义 |
|---|---|---|
| `protection` | `BOT_PROTECT_GATE` | 帖子受机器人保护（如 Odysseia-Protect 交互门槛） |
| `protection` | `BOT_PROTECT_REPLY_REQUIRED` | 需先回复再调用下载机器人 |
| `protection` | `BOT_PROTECT_CONSENT_REQUIRED` | 需同意协议或前置确认 |
| `protection` | `BOT_PROTECT_QUOTA_HIT` | 机器人每日额度已达上限，整轮熔断 |
| `protection` | `BOT_PROTECT_NO_PANEL` | 无版本下拉框 / 无下载面板 |
| `protection` | `BOT_PROTECT_NO_RESOURCE` | 机器人未登记可下载资源 |
| `protection` | `BOT_PROTECT_NO_URL` | 已选版本但未返回直链 |
| `protection` | `BOT_PROTECT_PROBE_OK` | 0 额度只读探针成功读取菜单 |
| `protection` | `BOT_PROTECT_CMD_TIMEOUT` | 命令提交失败或网关交互超时 |
| `protection` | `CAPTCHA_OR_VERIFICATION_GATE` | 需人机验证或特定身份组解锁 |
| `access` | `ACCESS_FORBIDDEN_403` | HTTP 403 无权限，永久标记跳过 |
| `access` | `USER_TOKEN_ENDPOINT_UNSUPPORTED` | HTTP 403 code 20002（仅 Bot 可调用端点） |
| `access` | `TARGET_NOT_FOUND_404` | 确定 404（仅此项计入软删） |
| `access` | `ACCESS_SKIPPED_CACHED` | 命中本地/云端 403 或已剔除缓存，跳过请求 |
| `crawl` | `INDEX_DISCOVER_ACTIVE` / `INDEX_DISCOVER_ARCHIVED` | 活跃帖 / 归档帖发现 |
| `crawl` | `TARGETED_OP_PIN_START` / `TARGETED_OP_PIN_PAGE` / `TARGETED_OP_PIN_DONE` / `TARGETED_OP_PIN_PARTIAL` | `op+pin+bot+linked` 定向抓取全生命周期 |
| `crawl` | `TARGETED_OP_PIN_SKIP_UNCHANGED` | 水位未变化，0 请求跳过 |
| `crawl` | `PIN_SYNCED` / `LINKED_MSG_RESOLVED` | `/pins` 标注同步 / `?around=` 顺链解析 |
| `crawl` | `FULL_THREAD_DONE` | 全楼层抓取完成 |
| `crawl` | `REBUILD_SOURCE_MISSING` | 重建帖补档源链接失效（保留元数据） |
| `crawl` | `PASSWORD_HINT_DETECTED` / `EXTERNAL_LINK_ONLY` / `ATTACHMENT_EXPIRING` | 密码提示 / 仅外链 / 附件签名将过期 |
| `network` | `RATE_LIMITED_429` / `NETWORK_TIMEOUT` / `INCOMPLETE_READ` | 429 退避 / 超时 / 断流 |
| `sync` | `SYNC_LOCAL_HIT` | 命中本地镜像仓，节省 Discord 请求 |
| `sync` | `SYNC_INDEX_PUSHED` / `SYNC_INDEX_PULLED` / `SYNC_CONFLICT_MERGED` | 双向索引同步 |
| `sync` | `SYNC_BUDGET_GUARD_HIT` | D1 每日写入预算硬顶触发 |
| `sync` | `RECORD_TYPE_AUTO_ADDED` | 新事件类型自动登记至白名单 |

---

## 6. 双向镜像同步 HTTP 契约（Cloudflare Worker）

均挂在 `edge/cf_worker/` 下，强鉴权（管理员 / `SYNC_SERVICE_TOKEN`）：

- `POST /v1/sync/mirror/coverage-check`：输入 `threads: [{thread_id, last_message_id}]`，返回每个帖子的 `action: "skip_local" | "delta" | "fetch" | "skip_protected"`、`last_seen_msg_id`、`access_state`、`coverage_level`。
- `POST /v1/sync/mirror/pull`：按 `since_updated_at` 增量拉取云端 `guilds`、`channels`、`authors`、`threads`、`thread_tags`、`thread_pins`、`thread_crawl_index`、`record_types`、`crawl_tasks`（绝不含 `thread_messages`）。
- `POST /v1/sync/mirror/push`：接收本地镜像仓推送的轻索引增量、`thread_crawl_index`、`record_types` 与摘要 `crawl_events_summary`（按 `content_hash` / 时间水位合并，超额触发预算熔断，滚动裁剪 `crawl_events_summary` 至 5000 条）。
- `POST /v1/sync/tasks/claim` & `POST /v1/sync/tasks/ack`：无状态 Worker 领取与回写定向抓取任务，带租约超时自动回收。

---

## 7. 定向 `op+pin+bot+linked` 全量速率档位建议

| 档位 | `global_rps` | `bucket_rps` | `max_inflight` | `bot_cmd_rps` | 说明 |
|---|---:|---:|---:|---:|---|
| `stealth` | `1.0` | `0.5` | `1` | `0.07` | 极低频挂机巡检 |
| `targeted_op_pin`（建议默认） | `4.0` | `1.6` | `3` | `0.15` | 贴近 Bocchi 实测 `4.2 req/s` 安全线下运行，按频道分桶 + 动态 `Retry-After`；机器人命令独立限速且遇上限即停 |
| `fast` | `6.0` | `2.5` | `4` | `0.25` | 仅建议短期白名单收缩回溯，必须配合 `local_coordinator` |

- 取消原 `max_pages=3` 硬截断错误：改为按 `page_budget_per_run` 分段推进 `op_cursor`，未到顶记 `TARGETED_OP_PIN_PARTIAL` 并保存游标下次无损续传。
- 消息过滤默认 `keep_tags = ["op", "pin", "bot", "linked"]`，丢弃 `other` 并计入 `other_skipped`。

---

## 8. 兼容迁移与实施顺序

1. 拍板第 9 节待定项后，将本 RFC 置为 `Accepted`。
2. 补齐 `src/ody_core/`：`record_types` 白名单与自动登记、`op`/`pin`/`bot`/`linked` 分类器、保护提示识别器、无状态 Worker ID 与 `guild`/`category` 模型。
3. 升级 `src/ody_adapters/`：`discord_rest.py`（修复 User Token `/messages/{tid}` → `?around={tid}`、`fetch_guild_channels`、per-channel 分桶、`op+pin` 增量翻页 + `/pins` + `?around=` 顺链）、`sqlite.py`/`archive_sqlite.py`/`d1.py`（增量补列与新表）。
4. 升级 `edge/cf_worker/`：真频道树拉取、白名单硬过滤、`/v1/sync/mirror/*` 与 `/v1/sync/tasks/*`、Cron 跳过已覆盖帖 + 清理 `index.js:183` 硬编码。
5. 升级 `src/ody_runtime/`：统一 `odysseia` Worker `--source-mode local-first` 与 `mirror-sync` 命令、去硬编码、单测与集成测试。
6. 升级 `webpage/`：原上游 `027c3ec` 分组侧边栏（真实 `guild_name`/`category_name`/`channel`）、白名单勾选 UI、清零全部硬编码默认值、多视口无头 CDP 审计。
7. 执行远端 D1 增量迁移与 Worker 部署、清理（软删）49 条非白名单旧帖（按确认结论）、验证 `just lint` / `just check-edge` / `just test` / `just web-build` 全绿并推送 `origin/main`。

---

## 9. 已拍板决议（2026-12-29）

1. **云端 Worker 与统一 Python Worker 分工**：双层协同——CF Worker 承担 API、前端、`/v1/sync/mirror/*` 与 `/v1/sync/tasks/*` 双向轻索引同步端点与低频新帖发现入队（复用覆盖索引避免重复请求）；统一无状态 Python Worker（`odysseia`）承担全部 `op`/`pin`/`bot`/`linked` 定向全量抓取与保护记录。
2. **非白名单频道与 49 条旧帖处置**：API（`/v1/meta/channels` 与 `/v1/search`）严格按 `sync_config.channel_ids` 白名单过滤（管理员传 `?include_unlisted=1` 可见全量），并将被剔除 12 频道的 49 条旧帖标记 `is_deleted=1` 软删除保留历史。
3. **定向全量默认速率档位**：定向标准档 `global_rps=4.0 / bucket_rps=1.6 / max_inflight=3`（按频道分桶 + 动态 `Retry-After`），机器人交互独立 `<=0.15 QPS` 熔断通道。
4. **前端风格**：完全还原原上游 `027c3ec` 侧边栏（真实服务器图标/名称 + 分类分组 + 频道）与极简卡片底栏（将收藏/关注/书单动作收进详情弹窗），清零全部硬编码。
5. **凭据边界**：排查本机已有忽略文件/配置与 Cloudflare Secret `DISCORD_TOKEN`（绝不打印或提交明文 Token）。
