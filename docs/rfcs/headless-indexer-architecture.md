# Headless Low-Privilege Indexer & Multi-Deployment Architecture

- **Status**: Accepted（白纸最优架构已终审批准，正在实施 Phase 1）
- **Scope**: `src/ody_core/`、`src/ody_adapters/`、`src/ody_runtime/`、`edge/cf_worker/`、`webpage/`、`contracts/`、`config/profiles/`、`deploy/`
- **Branch Context**: 基于 `feat/local-offline-index` (`2cd2b87`) 重构演进

---

## 1. 背景与现状实测缺陷

原 `Odysseia-Forum` 主线（`bot_main.py`）将 Discord Bot Gateway、FastAPI、SQLite FTS5 (`rjieba`) 与 9 个 Cogs 强耦合在单进程中，存在以下阻断 24h 低权稳定运行、多进程并发与防 429 的实测缺陷：

| 维度 | 代码证据 | 问题实质 |
|---|---|---|
| 限流/429 盲区 | `src/shared/api_scheduler.py:31-112` | 仅 `Semaphore(40)`，无 RPS/令牌桶/按路由桶限流，不解析 `429 Retry-After`，`_worker` 不重试 `HTTPException(429)` |
| 绕过调度器直调 REST | `src/indexer/cog.py:175`、`src/core/sync_service.py:75,254-261,326,386` | `archived_threads`、`history(limit=2)`、无界 `create_task(_save_author_to_db)`、重复 `fetch_channel`、`fetch_members` 均裸调或重复烧请求 |
| 全量重抓炸弹 | `src/auditor/cog.py:62-119` | 每轮打乱全库帖子每 4s 抓 1 条、跑完睡 60s 再重来；连续 5 次未找到即物理删除 |
| 前端/鉴权放大器 | `src/api/v1/routers/fetch_images.py:94-120`、`webpage/src/composables/useImageRecovery.js:19`、`src/api/v1/routers/auth.py:424`、`webauth/worker.js:180` | 独立 `httpx` 无缓存/无退避/无单飞合并；前端每 5s 批刷 10 条失效图；每次 `checkauth` 裸查成员接口 |
| 非必要权限与耦合 | `bot_main.py:226,248`、`src/ThreadManager/cog.py:226-339`、`src/indexer/views.py:24`、`start.sh:51-60` | 硬开 `intents.members`、全局 `tree.sync()`、互斥标签改帖/发信、14.5 分钟交互 Token 绑定、`sudo` 装 jemalloc |
| 单进程全局耦合 | `bot_main.py:266-348` | Bot、Indexer、Auditor、UpdateDetector(Gemini)、Banner、FastAPI 绑死在同一事件循环，路由靠模块全局变量注入，无法多进程横向扩缩 |
| 启动与路由缺陷 | `src/shared/database.py:124-130`、`src/api/main.py:74-81`、`src/core/sync_service.py:124-199` | 每次启动强行 `thread_fts rebuild`+`optimize`；漏挂 `meta.router`；补档链接失效的重建帖被整帖丢弃 |
| 离线模式字段缺失 | `src/local_index/repository.py` | 仅 `LIKE` 查标题/摘要，缺少原站核心 `reaction_count` / `reply_count` / `last_active_at` / `thumbnail_urls` / 作者 / FTS5 / UCB1 |

---

## 2. 白纸最优架构评估（Zero-Sunk-Cost Trade-Off）

| 评估维度 | 方案 A：在 `bot_main.py` 上增量修补 | 方案 B：重微服务全家桶（Kafka + K8s + 多语言服务） | **方案 C（唯一推荐）：模块化六边形单体 + 多角色进程** |
|---|---|---|---|
| 解耦与换库/换后端 | 差（全局注入、Cog 与 ORM 绑死） | 过度工程，运维成本过高 | **最优**：7 个 `Protocol` Port + 插件注册表，核心域零 I/O/零驱动依赖 |
| 多进程多并发与 429 防护 | 差（单事件循环 + 无共享桶） | 强但无法免费部署 | **最优**：同一代码包拆多进程角色 + 共享限流/统一 Egress Proxy |
| 免费公网 24h 可达性 | 差（强依赖常驻 VPS） | 不可行（需付费云集群） | **最优**：端侧预分词增量同步 → Cloudflare Workers + D1 + R2 + Access |
| 历史包袱与维护面 | 极高（9 个 Cog + 双端 UI + 双轨代码） | 极高（多套运行栈） | **最低**：单真源 Schema、单份 OpenAPI 契约、唯一 `webpage/` 前端、`justfile` 单入口 |
| 上游依赖复用 | 易继续堆积补丁 | 引入大量重依赖 | 按需安装 `extras`，多机代理复用 `nirn-proxy` / `twilight-http-proxy` 等成熟开源实现 |

### 2.1 目标最优目录骨架（一开始即零耦合终态）

```text
Odysseia-Forum/
├── justfile                        # 唯一任务中控入口
├── pyproject.toml                  # 极简核心 + optional extras ([sqlite],[postgres],[redis],[discord],[tokenizer],[media],[s3],[d1],[api])
├── contracts/
│   ├── api.openapi.json            # 唯一机器可读 API 契约（由 pydantic Schema 自动生成）
│   └── schema.logical.json         # 方言无关逻辑表结构与事件信封真源
├── config/
│   └── profiles/{stealth,balanced,fast}.toml
├── src/
│   ├── ody_core/                   # 纯领域核心（门禁禁止 import 任何 DB/HTTP/Discord/FastAPI 库）
│   │   ├── models.py               # ThreadRecord / Author / Tag / IngestEnvelope / Job / Principal
│   │   ├── merge.py                # 纯函数字段级无损合并仲裁 + content_hash 计算
│   │   ├── ranking.py              # 纯函数 UCB1 / 综合排序公式
│   │   ├── rebuild_parser.py       # 纯函数重建帖识别与容错提取
│   │   ├── query_dsl.py            # 关键词/范围/时间/虚拟标签映射解析
│   │   ├── settings.py             # pydantic 分层配置 + ODY_* 环境变量校验
│   │   ├── registry.py             # 适配器插件注册表（支持 entry_points 外挂）
│   │   └── ports.py                # 7 大抽象 Protocol 契约
│   ├── ody_adapters/               # 全可插拔实现（彼此零互相引用）
│   │   ├── source/                 # discord_bot_readonly, discord_rest_poll, external_snapshot
│   │   ├── storage/                # sqlite, postgres, d1, jsonl
│   │   ├── search/                 # sqlite_fts5, postgres_fts, d1_fts5, meilisearch(扩展位)
│   │   ├── queue/                  # sqlite_queue, postgres_queue, redis_queue(扩展位)
│   │   ├── ratelimit/              # inprocess, local_coordinator, http_egress_proxy, redis_bucket(扩展位)
│   │   ├── auth/                   # cf_access, local_auth, api_token, discord_oauth_cached
│   │   ├── media/                  # cloudflare_r2, s3_compatible(扩展位), local_disk, url_only_refresh
│   │   └── tokenizer/              # rjieba_tokenizer（预分词 + 可选查询分词）
│   └── ody_runtime/                # 无状态进程角色与统一 CLI (odysseia)
│       ├── cli.py                  # doctor / migrate / import-snapshot / discover / worker / gateway / export-delta / push-d1 / reindex-fts / serve
│       ├── roles/                  # discover, crawl_worker, cover_worker, sync_worker, gateway_relay, db_writer, ratelimit_daemon
│       └── api/                    # FastAPI 薄壳（仅调 SearchAdapter/StorageAdapter/AuthProvider，零全局变量）
├── edge/
│   └── cf_worker/                  # 轻量 TS Cloudflare Worker（实现同一 contracts/api.openapi.json，直连 D1/R2/Access）
├── webpage/                        # 唯一 Vue3 + Pinia + Tailwind 前端基座（零硬编码，对接 OpenAPI）
├── deploy/                         # 四形态即用模板
│   ├── systemd-user/               # 形态 A：无 root 常驻 + timer
│   ├── cloudflare/                 # 形态 B：wrangler.toml + Pages/Access/D1/R2 配置模板
│   ├── compose/                    # 形态 C：rootless Docker/Podman 全栈编排
│   └── cron/                       # 形态 D：REST 增量定时 + 可选 GH Actions 模板（附 IP 风控提示）
└── tests/
    ├── unit/                       # ody_core 纯函数与静态导入边界测试
    ├── contract/                   # 跨所有 Storage/Search/Queue/RateLimit/Auth 适配器共享契约套件
    └── integration/                # Mock Discord 429/500/404 与多进程并发压测
```

---

## 3. 核心架构支柱：CQRS 轻量化 + 七大 Port 矩阵

### 3.1 写入真源与可重建读投影（轻量化 CQRS）
- **写面唯一入口**：所有数据源（低权 Bot / REST 轮询 / 外部快照 DB）先标准化为不可变 `IngestEnvelope(schema_version, source, observed_at, entity_type, payload)`，再经纯函数 `ody_core.merge` 做**字段级无损合并**（空值不覆盖、统计按新鲜度更新、重建帖补档失效保留主元数据）。
- **幂等去重与增量游标**：计算规范 `content_hash`；无变更直接跳过写入、不推进单调 `change_seq`、不触发 FTS 重建与 D1 推送。
- **读面可重建投影**：`sqlite_fts5`、`postgres_fts`、`d1_fts5`、`meilisearch` 全部视为纯读投影，换数据库或换搜索引擎只需切换适配器并按 `change_seq` 从 `StorageAdapter` 或中性 `jsonl` 归档回放，**业务与前端零感知**。

### 3.2 七大抽象契约（Ports & Adapters）

| Port | 核心职责 | 首批实现 | 外挂扩展方向 |
|---|---|---|---|
| `SourceAdapter` | 频道/归档发现、首楼/2楼/作者读取 | `discord_bot_readonly`、`discord_rest_poll`、`external_snapshot` | 通用 JSON 归档包、其他论坛源 |
| `StorageAdapter` | 幂等 Upsert、字段仲裁、游标、`change_seq`、作者/标签缓存、软删 | `sqlite`、`postgres`、`d1`、`jsonl` | MySQL/MariaDB、LibSQL/Turso、DuckDB |
| `SearchAdapter` | 多维筛选、全文检索、UCB1 排序、虚拟标签映射 | `sqlite_fts5`、`postgres_fts`、`d1_fts5` | Meilisearch、Typesense、OpenSearch |
| `JobQueueAdapter` | 幂等入队（`dedupe_key`）、优先级、租约领取、心跳回收、死信 | `sqlite_queue`、`postgres_queue` | Redis Streams、NATS |
| `RateLimitAdapter` | 全局+按 `X-RateLimit-Bucket` 令牌桶、`429 Retry-After` 同步暂停、熔断、单飞合并 | `inprocess`、`local_coordinator`、`http_egress_proxy` | Redis Lua 分布式令牌桶 |
| `AuthProvider` | 中性会话校验，返回 `Principal` | `cf_access`、`local_auth`、`api_token`、`discord_oauth_cached` | OIDC、Passkey、Authelia 反代头 |
| `MediaCacheAdapter` | 异步写入/读取压缩 WebP 封面、TTL 检查、重签冷却队列 | `cloudflare_r2`、`local_disk`、`url_only_refresh` | 任意 S3 兼容存储（MinIO/B2） |

> **静态边界门禁**：`tests/unit/test_arch_boundaries.py` 强制校验 `src/ody_core/` 零 `import` 驱动/网络/Web 框架；`src/ody_adapters/<port>/<impl>` 彼此零交叉依赖；`src/ody_runtime/api` 零 Bot Token 与零全局变量注入。

---

## 4. 多进程多并发拓扑与跨进程防 429

```mermaid
flowchart TB
    subgraph Triggers["事件与调度层 (可选组合)"]
        GW["gateway (0~1 进程)<br/>只收事件投任务, 不写库"]
        DISC["discover (1 进程/timer)<br/>活跃/归档分级游标枚举"]
    end

    subgraph Queue["JobQueueAdapter (跨进程租约)"]
        Q["sqlite_queue / postgres_queue / redis"]
    end

    subgraph Workers["无状态多进程 Worker 池"]
        W["worker × N<br/>解析首楼/重建帖/作者/rjieba 预分词"]
        CW["cover-worker × M<br/>低优抓取压缩 WebP 封面"]
        SW["sync-worker (1~K)<br/>按 change_seq 批写 D1/JSONL"]
    end

    subgraph RL["全局共享 RateLimit / Egress 层"]
        PROXY["local_coordinator / redis / http_egress_proxy<br/>唯一持有 Bucket 状态 & Retry-After 熔断"]
    end

    subgraph Storage["Write True Source + Read Projections"]
        DB["SQLite (WAL+db_writer) / Postgres"]
        D1EXP["Cloudflare D1 / Cold JSONL"]
        MC["MediaCache: R2 / Local Disk"]
    end

    subgraph Serve["无状态只读 API × K (零 Bot Token)"]
        API["FastAPI (--workers K) / CF Worker (TS)"]
        AUTH["AuthProvider (cf_access / local / oauth_cached)"]
        UI["webpage/ (Vue3 唯一基座 / CF Pages)"]
    end

    GW --> Q
    DISC --> Q
    Q --> W
    Q --> CW
    W --> PROXY --> DC["Discord REST API"]
    CW --> MC
    W --> DB
    DB --> SW --> D1EXP
    AUTH --> API
    DB --> API
    D1EXP --> API
    MC --> UI
    API --> UI
```

### 4.1 并发安全与防 429 铁律
- **SQLite 多进程模式**：`WAL` + `busy_timeout=10000` + `synchronous=NORMAL` + 单一 `db_writer` 串行批提交（杜绝多进程 `SQLITE_BUSY`），多 API 进程只读并发连接池；彻底删除启动时 `thread_fts rebuild` + `optimize`。
- **Postgres 真多进程模式**：连接池多进程并发读写 + `SELECT ... FOR UPDATE SKIP LOCKED` 无锁抢占任务，支持跨主机扩缩。
- **多进程不炸 429 门禁**：当 `worker.procs > 1` 时，`odysseia doctor` 强制拒绝 `ratelimit.adapter = "inprocess"`（fail-closed）；单机用 `local_coordinator`（Unix Socket/本地令牌桶 daemon），容器/跨机优先走成熟开源 `http_egress_proxy`（如 `nirn-proxy` 或 `twilight-http-proxy`）或 Redis 令牌桶，确保数学上全局不超发。
- **低权运行**：仅需目标频道 `View Channel` + `Read Message History`；关闭 `intents.members`、关闭 `tree.sync()`、关闭全部改帖/发信写操作；去除 `sudo` 依赖。

---

## 5. 规范 Metadata Schema 与跨引擎中文检索

### 5.1 核心逻辑表
- `channels`：`channel_id` (PK), `guild_id`, `name`, `kind`, `available_tags_json`, `active_cursor`, `archive_before_ts`, `last_discovered_at`, `last_reconciled_at`
- `authors`：`author_id` (PK), `name`, `global_name`, `display_name`, `avatar_url`, `is_negative_cached`, `fetched_at`, `expires_at`
- `tags`：`tag_id` (PK), `channel_id`, `name`
- `threads`：
  - 标识与分类：`thread_id` (PK，API 序列化为字符串防 JS 精度丢失), `guild_id`, `channel_id`, `author_id`
  - 核心元数据：`title`, `first_message_content`, `first_message_excerpt`, `created_at`, `last_active_at`, `archived_at`, `is_archived`, `reaction_count`, `reply_count`, `latest_update_at`, `latest_update_link`, `display_count`, `collection_count`
  - 媒体与扩展：`thumbnail_urls_json`, `cover_key`, `cover_status`, `source_url_expires_at`, `has_card`, `card_meta_json`, `is_rebuild`, `rebuild_status`
  - 预分词检索列：`title_tokens`, `excerpt_tokens`（采集/导入端由 Python `rjieba` 生成空格分隔小写词元）
  - 合并与同步追踪：`primary_source`, `field_provenance_json`, `content_hash`, `change_seq`, `updated_at`
  - 软删保护：`is_deleted`, `missing_since`, `missing_count`, `next_recheck_at`（`429`/`403`/`5xx`/超时绝不递增 `missing_count`；仅确定 `404` 递增并设冷却，默认禁物理删除）
- `thread_tags`：`(thread_id, tag_id)` 复合主键 + `tag_name`
- `attachments_meta`：`attachment_id` (PK), `thread_id`, `filename`, `content_type`, `size_bytes`, `source_url`, `local_rel_path`, `r2_key`, `sha256`
- `jobs`：`job_id` (PK), `dedupe_key` (UNIQUE), `kind`, `payload_json`, `priority`, `status`, `attempts`, `run_after`, `lease_owner`, `lease_until`, `last_error`
- `sync_state`：`target_name` (PK), `last_change_seq`, `last_synced_at`, `rows_written_today`, `quota_day_utc`

### 5.2 零扩展跨引擎中文全文检索
- **写入端**：SQLite 与 D1 统一建原生 `FTS5(tokenize='unicode61')` 索引 `title_tokens`、`excerpt_tokens`；Postgres 建 `tsvector`（`simple` 配置）+ `pg_trgm` GIN。
- **查询端**：Python API 直接复用 `rjieba` 对搜索词同构分词；Cloudflare Worker (TS) 零包体积优先采用 V8 内置 `Intl.Segmenter('zh-CN', { granularity: 'word' })` 切词并经 Phase 3 实测确认 `workerd` 兼容性与短词命中率（必要时配合双字 ngram/精确短语回退），CPU 占用远低于 10ms 免费红线。

---

## 6. 免费服务配额实测预算（Cloudflare Official Docs）

> 以下额度引自 Cloudflare 官方文档（`developers.cloudflare.com`，实际以部署时控制台为准）：

| 服务 | 免费配额 | 架构预算与熔断保护 |
|---|---|---|
| Workers | 100,000 req/天、10 ms CPU/req、128 MB RAM、50 subrequests/req | 预分词移至采集端；Worker 只做 JWT 校验 + 参数化 D1 查询 + JSON 返回 |
| D1 | 5,000,000 rows read/天、100,000 rows written/天、500 MB/DB、5 GB 总量（最多 10 DB）、1,000 subrequests/inv | `sync-worker` 维护 `rows_written_today` 硬顶（默认 `70,000`/天，为 FTS5 倒排索引写放大预留 30% 余量）；`content_hash` 跳过未变行；单库逼近 400 MB 支持分库路由 |
| R2 | 10 GB 存储/月、1M Class A/月、10M Class B/月、零出口流量费 | 仅存压缩 WebP 封面缩略图（`640px`, q78，约 25–45 KB/张，10 GB 可存 ~22–40 万张） |
| Zero Trust / Access | 最多 50 用户、50 应用、24h 日志 | 个人公网 1–5 人使用零费用，前后端统一鉴权，零 Discord 429 |
| Pages | 静态托管 `webpage/dist` | 零后端成本，绑定 CF Access 全站强鉴权 |

> **风险说明**：GitHub Actions 公共 Runner 出口 IP 易触发 Discord/CF 边缘 429/1015，仅作为可选备份定时入口；主采集推荐运行在自管低频节点或可控代理容器。

---

## 7. 配置真源、参数预设与统一 CLI

### 7.1 配置优先级（`pydantic` 强校验 fail-closed）
1. `config/profiles/{stealth,balanced,fast}.toml`
2. `$ODY_CONFIG_FILE`
3. `ODY_*` 环境变量（最高优先级，适配 Docker / CF Secrets / CI）

### 7.2 预设参数表

| 参数组 | 参数名 | `stealth` | `balanced`（默认） | `fast` | 作用 |
|---|---|---:|---:|---:|---|
| 限流 | `ratelimit.global_rps` | 1.0 | 3.0 | 8.0 | 全局 Discord REST 请求上限 |
| 限流 | `ratelimit.bucket_rps` | 0.5 | 1.5 | 3.0 | 单路由桶默认速率上限 |
| 限流 | `ratelimit.max_inflight` | 1 | 2 | 4 | 全局最大在飞 HTTP 请求数 |
| 退避 | `ratelimit.max_429_retries` | 6 | 5 | 4 | 单请求遇 429 最大重试次数 |
| 退避 | `ratelimit.cb_threshold` | 3 | 5 | 8 | 连续全局 429 熔断阈值 |
| 退避 | `ratelimit.cb_cooldown_s` | 300 | 180 | 90 | 熔断后冷却秒数 |
| 并发 | `worker.procs` | 1 | 2 | 4 | 采集 Worker 进程数 |
| 并发 | `worker.cover_procs` | 1 | 1 | 2 | 封面异步压缩 Worker 进程数 |
| 并发 | `api.workers` | 1 | 2 | 4 | 只读 API Worker 进程数 |
| 采集 | `ingest.second_msg_only_if_rebuild` | `true` | `true` | `true` | 普通帖仅抓首楼 1 次；重建特征才抓 2 楼 |
| 采集 | `ingest.author_cache_ttl_h` | 168 | 72 | 24 | 作者元信息正缓存小时数（负缓存 24h） |
| 采集 | `ingest.fetch_thread_members` | `false` | `false` | `false` | 默认关闭 |
| 增量 | `ingest.active_poll_interval_m` | 30 | 10 | 3 | 无 Gateway 模式活跃帖轮询间隔（分） |
| 增量 | `ingest.archive_page_size` | 50 | 100 | 100 | `archived_threads` 单页批大小 |
| 增量 | `ingest.archive_page_delay_s` | 3.0 | 1.2 | 0.5 | 归档分页间最小抖动休眠基线 |
| 增量 | `ingest.reconcile_stale_after_d` | 30 | 14 | 7 | 历史归档帖低频复核周期（天） |
| 软删 | `ingest.soft_delete_min_404` | 3 | 3 | 5 | 连续确定 404 后标软删阈值 |
| 封面 | `media.cover_max_width` / `webp_q` | 480 / 75 | 640 / 78 | 800 / 82 | WebP 封面尺寸与质量 |
| 封面 | `media.refresh_queue_rps` | 0.2 | 0.5 | 1.0 | 服务端单飞重签队列速率上限 |
| 同步 | `sync.d1_daily_write_budget` | 50000 | 70000 | 85000 | D1 每日最大写入行预算（含估算 FTS 开销） |
| 同步 | `sync.d1_batch_rows` | 200 | 500 | 1000 | 增量推送批大小 |

### 7.3 统一 CLI（收口至 `justfile`）
```text
odysseia doctor                  # 配置/权限/DB/多进程限流安全自检 (fail-closed)
odysseia migrate                 # 目标 StorageAdapter 迁移 (sqlite/postgres/d1)
odysseia import-snapshot         # 只读导入外部快照 DB（兼容 odysseia-crawler）并预分词
odysseia discover                # 分级枚举频道与归档游标入队
odysseia worker --kind <crawl|cover|sync> --procs N
odysseia writer                  # SQLite 模式专用单写者批提交进程
odysseia ratelimit-daemon        # 单机多进程共享限流协调进程
odysseia gateway                 # 可选轻量低权 Gateway 监听器（仅投任务）
odysseia export-delta            # 按 change_seq 导出中性 JSONL/SQL 增量包
odysseia push-d1                 # 带日写入预算保护的 D1 批量幂等推送
odysseia reindex-fts             # 按需重建预分词与 FTS 读投影
odysseia serve --workers K       # 无状态只读 API（可选托管 webpage/dist）
```

---

## 8. 四大部署形态对照

| 形态 | 进程组合 | 默认适配器组合 | 适用场景 |
|---|---|---|---|
| **A. 本机/VPS 无 root 常驻** | `systemd --user`（`discover.timer` + `ratelimit-daemon` + `writer` + `worker` × N + `cover` + `api` × K + 可选 `gateway`） | `sqlite` + `sqlite_queue` + `local_coordinator` + `local_disk` + `local_auth` | 单机最稳、零容器、零费用 |
| **B. 混合云免费公网 24h** | 采集端跑在 A/D + `sync-worker` 增量推送至 CF（Pages + Workers + D1 + R2 + Access） | 端侧 `sqlite` → 边缘 `d1`/`d1_fts5` + `cloudflare_r2` + `cf_access` | 关机也可公网 24h 鉴权搜索，100% 免费 |
| **C. 全容器化多组件编排** | `deploy/compose/compose.yaml`（rootless Docker/Podman：`postgres` + `egress-proxy` + `discover` + `worker` × N + `cover` + `sync` + `api` × K + `web`） | `postgres` + `postgres_queue` + `http_egress_proxy` + `s3/local_disk` + 可选 `auth` | 真多进程并发、可跨节点扩缩 |
| **D. 定时任务增量模式** | Cron / `systemd --user` timer / 可选 GH Actions 执行 `discover && worker --drain && push-d1` | `discord_rest_poll` + `sqlite`/`jsonl` + `d1` + `url_only_refresh`/`r2` | 无常驻 Bot 进程、低资源占用 |

---

## 9. 零包袱清理与旧代码处置（待终审确认）

按“一开始就是最优设计、零双轨过渡层”原则，开工时一次性清理强耦合旧单体（不再长期并行维护两套模型、两套查询和两套 UI）：
- **待拍板项**：原 `bot_main.py` 及 Discord 交互写操作 Cogs（`src/banner/`、`src/config/`、`src/collection/`、`src/preferences/`、`src/update_detector/`、`src/ThreadManager/` 写逻辑、`src/local_index/` 内置 HTML）——建议**直接删除**（Git 历史与 `upstream` 仍完整可查），或在开工前明确哪些业务功能（如书单/收藏/Banner）需迁入新 `ody_core` + `StorageAdapter`！

---

## 10. 实施路线与验收门禁

1. **Phase 1 — 核心骨架、契约与优先 Metadata 闭环**
   - 落地 `contracts/`、`config/profiles/`、`ody_core/`（7 大 Port、无损合并、`rjieba` 预分词、UCB1、重建帖容错）、`ody_adapters/{source,storage/sqlite,storage/jsonl,search/sqlite_fts5,queue/sqlite_queue,ratelimit/inprocess+local_coordinator,tokenizer/rjieba}`、`ody_runtime/` CLI + `justfile` + 静态架构边界测试 + Mock 429/500/404/多进程共享桶单测。
2. **Phase 2 — 真多数据库多进程与统一出口代理**
   - 落地 `postgres` + `postgres_queue` (`SKIP LOCKED`) + `postgres_fts` + `http_egress_proxy` 集成 + 共享 Contract Test Suite 在 `sqlite`/`postgres` 双全绿。
3. **Phase 3 — Cloudflare 免费公网边缘层与三模鉴权**
   - 落地 `d1` / `d1_fts5` / `cloudflare_r2` / `sync-worker` 日写入预算保护 + `edge/cf_worker/`（实现同一 OpenAPI + `Intl.Segmenter` 实测验证）+ `cf_access` / `local_auth` / `discord_oauth_cached`。
4. **Phase 4 — 唯一前端动态化与四形态部署交付**
   - 改造 `webpage/` 对接 OpenAPI 动态配置与服务端单飞封面刷新 + 交付 `deploy/` 四形态模板 + 多视口无头 CDP 几何审计。
