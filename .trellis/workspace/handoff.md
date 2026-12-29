# Odysseia-Forum 生产上线与交接清单

- **交接/更新时间**：2026-12-29 14:58（Asia/Taipei）
- **仓库路径**：`/home/jiozhaoyue/Repo/Github-repo/jiozhaoyue-fork/Odysseia-Forum`
- **唯一主分支**：`main`
- **生产域名（浏览器 CF Access 入口）**：`https://odysseia-indexer.zhaoyuecst.us.ci`
- **无头机机同步端点（`AUTH_MODE=cf_access` + `SYNC_SERVICE_TOKEN` 鉴权）**：`https://odysseia-indexer.jiozhaoyue.workers.dev`
- **CF Worker 当前版本**：`b2770a85-1fa7-4dc2-82b6-c344385f7fb5`
- **运维/RBAC/报警手册**：[docs/operations-and-rbac.md](../../docs/operations-and-rbac.md)
- **架构设计 RFC**：[docs/rfcs/mirror-sync-and-unified-crawler.md](../../docs/rfcs/mirror-sync-and-unified-crawler.md)
- **当前真实状态**：**Stage A–E 全部完成并实测闭环上线**（白名单严格过滤 + 远端 D1 49 条历史越界帖软删 + 真 Discord 频道/分类树 + 零硬编码极简前端 + `op/pin/bot/linked` 定向抓取与 `record_types` 自动白名单 + 无状态云-本地双向轻索引镜像 + 14/14 无头 CDP 巡检零报错）。

## 一、已完成的核心能力与架构升级

### 1. 无状态两层协同与双向轻索引镜像
- **云端（Cloudflare Workers + D1）**：负责 API、前端静态资源、`/v1/sync/mirror/{coverage,pull,push}`、`/v1/sync/tasks/{claim,complete}`、`/v1/meta/guilds`、`/v1/admin/channels/sync`、`/v1/admin/record-types`、`/v1/admin/crawl-events`，以及低频发现/入队。
- **本地无状态 Worker（`ody_runtime`）**：移除 `socket.gethostname()` 设备指纹，改为随机 `make_stateless_worker_id()`；支持 `op/pin/bot/linked` 定向采集、`record_types` 自动注册与 `RECORD_TYPE_AUTO_ADDED` 审计事件、保护信号（反爬/403/429）记录，以及云-本地 `$ODY_DATA_ROOT/db/odysseia.db` 双向幂等镜像。
- **机密与配置隔离**：`SYNC_SERVICE_TOKEN`（64 位十六进制）已写入 CF Worker Secret 及本机 `~/.config/odysseia/worker.env`（`chmod 600`，含 `ODY_CLOUD_SYNC_URL` 与 `ODY_SYNC_SERVICE_TOKEN`，绝不入库）。实测未带 Token 访问 `workers.dev` 返回 `401`（fail-closed），携带 `Authorization: Bearer` 返回 `200`。

### 2. 白名单严格过滤与真频道分类树
- `/v1/meta/channels` 与 `/v1/search` 在云端 Worker 与本地 FastAPI 均强制按白名单过滤（管理员传 `?include_unlisted=1` 或 `include_unlisted: true` 可查看全量）。
- 远端 D1 `odysseia-index`（`48d5e9b4-9e0a-427f-bcd9-f35934b470c6`）已执行非白名单历史帖软删：`49` 条置 `is_deleted = 1`，线上公开搜索 `total = 774`（总库 `823` 条）。
- 实测触发 `POST /v1/admin/channels/sync` 同步真 Discord 服务器与分类树：
  - `类脑ΟΔΥΣΣΕΙΑ`（`1134557553011998840`，带 CDN 图标）：10 个白名单频道，覆盖 `角色卡`（5）、`资源区`（4）、`提问 | 交流 | 教程`（1）。
  - `类脑ΙΛΙΑΣ`（`1380075940285124724`，带 CDN 图标）：6 个白名单频道，覆盖 `SFW`（3）、`NSFW-男性向`（3）。
- 实测运行双向镜像 `ODY_DATA_ROOT=/mnt/S770M/Derived/odysseia-v2 .venv/bin/python -m ody_runtime --profile targeted mirror-sync --direction both --limit 200`，成功将 2 个服务器、73 个频道（含 16 白名单与真实分类名）、38 条 `record_types` 及 800+ 帖子同步至本地 SQLite。

### 3. 极简前端与零硬编码（`webpage/`）
- 清除 `config.js`、`index.html`、`BannerCarousel.vue`、`SyncConfigModal.vue` 中硬编码站点标题，改由运行期 `/v1/meta/config` 驱动；清理 `deploy/cloudflare/README.md` 硬编码本机路径为 `$ODY_DATA_ROOT`。
- `AppSidebar.vue` 展示真实服务器图标/名称与 Discord 分类 → 频道二级树。
- `ResultCard.vue` 保持极简底栏，所有操作收口至 `DetailOverlay.vue`。
- `SyncConfigModal.vue` 支持按真频道树勾选白名单、「刷新真频道树」按钮以及保护信号/事件摘要展示。

## 二、常用运维 CLI 命令

```bash
# 刷新真 Discord 频道与分类树（本地）
ODY_DATA_ROOT=/mnt/S770M/Derived/odysseia-v2 .venv/bin/python -m ody_runtime --profile targeted sync-channels

# 双向云-本地轻索引镜像（自动读取 ~/.config/odysseia/worker.env）
ODY_DATA_ROOT=/mnt/S770M/Derived/odysseia-v2 .venv/bin/python -m ody_runtime --profile targeted mirror-sync --direction both --limit 200

# 定向抓取单帖（op/pin/bot/linked + record_types 自动白名单）
ODY_DATA_ROOT=/mnt/S770M/Derived/odysseia-v2 .venv/bin/python -m ody_runtime --profile targeted crawl-targeted <thread_id>

# 查看本地已注册 record_types
ODY_DATA_ROOT=/mnt/S770M/Derived/odysseia-v2 .venv/bin/python -m ody_runtime --profile targeted record-types
```

## 三、全量验证结果

- `just lint`：0 错误。
- `just test`：40 passed, 1 skipped（live Postgres）。
- `just check-edge`：10/10 PASS。
- `just web-build`：构建通过（0 错误）。
- `node tests/ui_audit/cdp_audit.mjs`：14/14 检查项通过（0 failures, 0 httpErrors, 0 consoleErrors, 0 externalForbidden）。
