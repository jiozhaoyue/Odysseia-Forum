# Odysseia-Forum 生产上线与交接清单

- **交接时间**：2026-12-29 13:07（Asia/Taipei）
- **仓库路径**：`/home/jiozhaoyue/Repo/Github-repo/jiozhaoyue-fork/Odysseia-Forum`
- **唯一主分支**：`main`（提交并推送至 `origin/main`）
- **生产域名**：`https://odysseia-indexer.zhaoyuecst.us.ci`（Worker Version `0a9ad5ad-09c0-470c-baa0-9885d0abc0c3`）
- **整体状态**：**代码、契约、D1 扩展列 migration、前端动态化与调参界面、单测与新版本 Worker 部署均已完成**；**唯一上线阻塞项是误名 Secret 清理 + 轮换 Token 并正确写入 `DISCORD_TOKEN` 后触发首轮生产同步实测**。

---

## 一、本轮已完成的关键修复与架构升级

### 1. Edge Worker 致命 Bug 全量修复与轻量化拆分
- **修复 5 处模板字符串丢失变量 Bug**（此前 `node --check` 无法检出，会导致线上发出空鉴权头/空 URL/恒为 `%%` 的查询）：
  - `edge/cf_worker/src/sync.js`：`auth_prefix` 鉴权头（原为空格）、`/guilds/{gid}/threads/active`（原缺 `gid`）、`/channels/{cid}/threads/archived/public?limit={n}&before={ts}`（原缺 3 个参数）。
  - `edge/cf_worker/src/index.js`：`/v1/cards?q=...` LIKE 绑定（原恒为 `%%`）。
- **零依赖 ESM 模块化拆分**：`edge/cf_worker/src/{helpers.js,sync.js,index.js}`。
- **同步与数据兼容加固**：
  - 按 `last_discovered_at ASC` 公平轮转全部频道（修复原 `channelIds.slice(0, 2)` 永远只扫前 2 个频道的 Bug），并支持 `reconcile_cooldown_hours` 冷却跳过。
  - 新增 `429 Retry-After` 退避写入 `next_run_after_ms`、`applied_tags` → `thread_tags` 同步、可选 `fetch_starter_message`、可配 `api_base`（可切自建出口代理）、结构化错误上报 `last_result_json`（不泄 Token）。
  - 修复 D1 100 绑定参数限制：`IN (...)` 与 `db.batch(...)` 统一按 `80` 分片；`user_search_preferences` 导入 upsert 补齐全部 18 列；日期区间改为 `substr(..., 1, 10)` 时区安全比较；补齐短语/`-exclude` 搜索 DSL 与 `channel_mappings` 虚拟标签；`/v1/cards|reviews|shortlist` 补齐 `offset` 与真实 `COUNT(*)` `total`。
  - 新增 `GET /v1/meta/config`（非敏感运行期站点/排序/功能开关配置），`GET /v1/meta/channels` 支持 `guild_id` 与 `thread_count`/游标返回。
  - 远端 D1 `sync_config` 已在线执行向后兼容增量加列：`settings_json TEXT NOT NULL DEFAULT '{}'`（保留既有 `id=1` 行及 2 服 / 16 频道白名单不变）；代码层面亦兼容无 `settings_json` 旧库。
  - `GET /v1/data/export?scope=all` 包含非敏感 `sync_config`（绝不含 `DISCORD_TOKEN`/`API_TOKEN`），`POST /v1/data/import` 支持热恢复。

### 2. 核心配置、CLI、FastAPI 与契约对齐
- `src/ody_core/settings.py` + `config/profiles/{balanced,stealth,fast}.toml`：新增 `source.auth_prefix`（兼容 `ODY_DISCORD_AUTH_PREFIX` 环境变量）、多服 `source.guild_ids`（兼容 `ODY_DISCORD_GUILD_IDS`）、`[ranking]`、`[ui]`、`media.refresh_batch_limit` 与完整 `[sync]` 参数。
- `src/ody_runtime/bootstrap.py`：已接入 `source.auth_prefix`（解决此前 P1 本地 User Token 跑 `capture-thread` 拼 `Bot ` 报 401 的问题）与 `build_archive_store`。
- `src/ody_runtime/roles/discover.py`：支持多服务器、空 `channel_ids` 回退读取库内频道、按 `sync.channels_per_run` 公平轮转及 `threads_per_channel` 限额。
- `src/ody_adapters/storage/archive_sqlite.py`：修复 `check_same_thread=False` 线程限制，并补齐只读查询方法。
- `src/ody_adapters/storage/personal_sqlite.py`：新增 `sync_config` 表及旧库自动 `ALTER TABLE` 补列 `settings_json`，支持 `get_sync_config` / `save_sync_config` 及 `scope=all` 导入导出。
- `src/ody_adapters/search/sqlite_fts5.py`：支持 `ucb_pool_size` 与 `available_tags_limit`。
- `src/ody_runtime/api/app.py` + `contracts.py` + `contracts/api.openapi.json`：对齐 `/v1/meta/config`、`/v1/sync/config`、`/v1/archive/summary`、`/v1/cards`、`/v1/reviews`、`/v1/shortlist`、`/v1/threads/{id}/archive`（单一真源 OpenAPI 3.1 无漂移测试护栏）。

### 3. 前端动态化与调参界面（`webpage/`）
- 启动时从 `/v1/meta/config` 拉取站点标题、默认排序、默认分页大小，移除硬编码 `limit: 20`、`last_active`、`[0, 10000000)` 范围。
- 修复关注列表 `author:` 过滤兼容 `name` / `display_name` / `global_name` / `username`。
- 新增 `webpage/src/components/SyncConfigModal.vue`（侧边栏「同步与系统」）：网页可视化热调全部同步节奏、鉴权前缀、服务器/频道白名单、API 基址、UCB1 权重/候选池、标签上限、图片刷新冷却与单批上限，并支持重置倒计时与「立即同步一次」。
- `DetailOverlay.vue` 懒加载 `/v1/threads/{id}/archive`，展示角色卡、版本、评审记录与置顶摘录。
- 零外部 CDN，构建产物约 `89 KB` gzip。

---

## 二、验证记录

- `just check-edge`：`node --check edge/cf_worker/src/*.js` + `node --test tests/unit/test_edge_worker.mjs` → **6 passed, 0 failed**。
- `just lint`：`ruff check` → **All checks passed**。
- `just test`：`pytest -v` → **35 passed, 1 skipped**（仅 live Postgres 按环境跳过）。
- `just web-build`：`vite build` → **built in 1.57s**。
- 无头 CDP 多视口 UI 审计（`tests/ui_audit/cdp_audit.mjs`）：`totalChecks: 14, failures: 0, httpErrors: 0, consoleErrors: 0, externalForbidden: 0`。
  - 已目视核验 `desktop-1440__search.png`、`desktop-1440__detail.png`、`mobile-390__search.png`、`mobile-390__mobile-drawer.png` 均正常。
  - **待顺手修的小点**：`desktop-1440__sync-config.png` 中因 `cdp_audit.mjs` 用 `document.querySelector('.fixed button')` 未关掉 `DataTransferModal`，导致截图里 `SyncConfigModal` 被遮挡，下轮将关闭按钮选择器改为明确关闭弹窗后重跑一次目视复核。

---

## 三、待办事项（按上线阻塞优先级）

### [P0 · 唯一上线阻塞] 1. 误名 Secret 紧急清理、轮换 Token 并写入 `DISCORD_TOKEN`
- **实测异常**：最新 `wrangler secret list` 显示不存在名为 `DISCORD_TOKEN` 的 Secret，但存在 1 个**把 Token 本体误填作 Secret 名称**的条目（`type: secret_text`，不在本文件中记录明文）。
- **处置步骤**（交由用户在终端执行）：
  1. **立即轮换该 Token**（User Token 改一次 Discord 密码或登出重登即可失效；Bot Token 去 Developer Portal 点 Reset Token）。
  2. **删除误名 Secret**：`cd /home/jiozhaoyue/Repo/Github-repo/jiozhaoyue-fork/Odysseia-Forum/edge/cf_worker; and npx wrangler secret delete <误填的 Secret 名称>`。
  3. **正确写入新 Token**（先输变量名 `DISCORD_TOKEN`，看到 `? Enter a secret value:` 后再粘新 Token）：
     ```fish
     npx wrangler secret put DISCORD_TOKEN
     ```
  4. **验收**：`npx wrangler secret list` 仅显示 `"name": "DISCORD_TOKEN"`。
  5. 浏览器登录 `https://odysseia-indexer.zhaoyuecst.us.ci`（Cloudflare Access 放行 `jiozhaoyue@proton.me`），点侧边栏「同步与系统」→「立即同步一次」（或 `POST /v1/sync/trigger?force=1`），核验 `GET /v1/health` 中 `thread_count` 从基线 `658` 增长、`sync_config.next_run_after_ms` 推进 `[180, 420]` 分钟、`channels.archive_before_ts` 轮转推进、无持续 `401`/`429`。

### [P1 · 可选] 2. 远端 D1 12 个已剔除频道的 49 条旧帖软删除
- 当前 2 服 / 16 频道白名单已在远端 D1 `sync_config` 生效（共 658 条，其中剔除的 12 频道旧帖占 49 条，当前仍 `is_deleted=0`）。如需在搜索结果隐藏，可执行：
  ```bash
  cd /home/jiozhaoyue/Repo/Github-repo/jiozhaoyue-fork/Odysseia-Forum/edge/cf_worker
  npx wrangler d1 execute odysseia-index --remote --command "UPDATE threads SET is_deleted = 1 WHERE channel_id IN ('1399019985460002958','1454734364679209042','1381148770351452170','1374594860316885054','1374491950161330277','1478612181791805532','1478602759824605184','1478601598988058784','1478601323007184977','1478612260929802352','1475904480255021086','1512412299460214896');"
  ```

### [P2 · 小项收尾] 3. 修正 `cdp_audit.mjs` 关闭弹窗选择器并目视复核 `sync-config` 截图
### [P2 · 仓外遗留] 4. `cross-ops-repo` 本地变更待按需提交推送（未在本轮触碰）
