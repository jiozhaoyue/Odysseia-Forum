# Odysseia Indexer (v2)

无头、低权限、可插拔多数据库/多后端、支持多进程并发与防 429 的论坛元数据索引平台。

架构提案与完整设计见 [docs/rfcs/headless-indexer-architecture.md](docs/rfcs/headless-indexer-architecture.md)，运维/多租户 RBAC/参数/报警手册见 [docs/operations-and-rbac.md](docs/operations-and-rbac.md)，API 唯一契约真源见 [contracts/api.openapi.json](contracts/api.openapi.json)，逻辑表结构见 [contracts/schema.logical.json](contracts/schema.logical.json)。

## 架构概览

- `src/ody_core/`：纯领域核心（DTO、7 大 `Protocol` Ports、字段级无损合并、UCB1 排序、重建帖容错解析、PNG `chara`/`ccv3` 解析、分层配置与插件注册表；AST 门禁禁止导入任何驱动/HTTP/Web 框架）。
- `src/ody_adapters/`：完全解耦的可插拔适配器（各端口目录零交叉引用）：
  - `source`: `discord_rest`（低权只读，仅需 `View Channel` + `Read Message History`）、`external_snapshot`（兼容 `odysseia-crawler` SQLite 只读导入）
  - `storage`: `sqlite`（WAL + 零启动重建）、`postgres`（`tsvector` + GIN）、`d1`（带日写入预算保护）、`jsonl`（中性冷备/回放）
  - `search`: `sqlite_fts5`、`postgres_fts`
  - `queue`: `sqlite_queue`（原子租约）、`postgres_queue`（`FOR UPDATE SKIP LOCKED`）
  - `ratelimit`: `inprocess`、`local_coordinator`（多进程共享令牌桶/熔断）、`http_egress_proxy`（统一出口代理）
  - `auth`: `cf_access`、`local_auth`（`scrypt` + HMAC）、`api_token`、`discord_oauth_cached`（TTL 缓存）、`none`（仅回环）
  - `media`: `local_disk`、`cloudflare_r2`（WebP 缩略封面压缩）
  - `tokenizer`: `rjieba`（默认）、`cjk_bigram`（零额外依赖）
- `src/ody_runtime/`：多进程角色（`discover` / `worker` / `writer` / `ratelimit-daemon` / `push-d1` / `serve`）与统一 CLI `odysseia`。
- `edge/cf_worker/`：Cloudflare Worker 边缘 API + Static Assets 同源托管（完整 RS256 JWKS Access 验签、D1 FTS5 + `Intl.Segmenter`、R2 封面、全部个人数据与导入导出接口）。
- `webpage/`：唯一 Vue 3 前端基座（零外部 CDN/字体依赖，本地 SVG 图标，动态频道、书单管理、收藏备注、关注列表、偏好设置、全站 JSON 导入导出）。
- **可选原版 Discord Bot 层（完整保留）**：`bot_main.py`、`alembic/`、`webauth/` 及 `src/{ThreadManager,api,auditor,banner,booklist,collection,config,core,indexer,models,preferences,search,shared,update_detector}/` 与 v2 核心层完全隔离（通过 `uv sync --extra bot` 按需安装依赖）。

## 环境准备（唯一依赖真源）

依赖与运行时锁定在 `.python-version`（`3.12`）、`pyproject.toml` 与 `uv.lock`：

```bash
just setup        # 执行 uv sync --all-extras --dev
just doctor       # 校验配置、已注册适配器与多进程限流安全约束
just lint         # ruff check src tests
just test         # pytest -v
just check-edge   # node --check edge/cf_worker/src/index.js
just web-build    # cd webpage && npm run build
```

## 常用命令（`justfile` 单入口）

```bash
just migrate
just import-snapshot /path/to/external-snapshot.db
just export-delta /path/to/delta.jsonl 0
just replay-delta /path/to/delta.jsonl
ODY_PROFILE=fast just ratelimit-daemon
ODY_PROFILE=fast just writer
ODY_PROFILE=fast just worker crawl 2
just push-d1
just serve 127.0.0.1 8765 1
```

## 四种部署形态模板

- **形态 A（本机/VPS 无 root 常驻）**：[deploy/systemd-user/README.md](deploy/systemd-user/README.md)
- **形态 B（混合云免费公网 24h）**：[deploy/cloudflare/README.md](deploy/cloudflare/README.md)
- **形态 C（全容器化多组件编排）**：[deploy/compose/compose.yaml](deploy/compose/compose.yaml)
- **形态 D（定时增量 / 可选 CI）**：[deploy/cron/odysseia-sync.sh](deploy/cron/odysseia-sync.sh) / [deploy/cron/github-actions.yml](deploy/cron/github-actions.yml)

> 代码与数据硬分离：数据库、缓存封面、密钥一律置于 `$ODY_DATA_ROOT` 或环境变量，严禁提交进代码仓。

## 许可证

MIT
