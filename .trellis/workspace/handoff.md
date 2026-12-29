# Odysseia-Forum 生产上线与交接清单

- **交接时间**：2026-12-29 13:37（Asia/Taipei）
- **仓库路径**：`/home/jiozhaoyue/Repo/Github-repo/jiozhaoyue-fork/Odysseia-Forum`
- **唯一主分支**：`main`（已提交并推送至 `origin/main`：`f3f086ba6c5c8c98d020a2de982efc6f6ce207c6`）
- **生产域名**：`https://odysseia-indexer.zhaoyuecst.us.ci`（Worker Version `e9be67aa-a6de-44c7-84b3-fe8ace96f6f8`）
- **运维/RBAC/报警手册**：[docs/operations-and-rbac.md](../../docs/operations-and-rbac.md)
- **整体状态**：**已全量上线并通过真实 Cloudflare 边缘 `13:30` Cron 验证**（`DISCORD_TOKEN` 已加密写入且误名 Secret 已删除；User Token `/threads/search` + `first_messages` + `authors` + Snowflake 活跃时间已生效；多租户 RBAC 强隔离 + Banner 审核 + Webhook/心跳报警 + 文档 + OpenAPI 契约同步完成；6 个新增 v2 弹窗/视图已回贴原上游 `027c3ec` `main.css` 类与 `<Transition>` 动效）。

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

## 二、本轮补充修复与上线验证记录（2026-12-29 13:31）

### 1. 多租户 RBAC 强隔离 + 实时检测报警 + 文档
- **运维手册**：新增 [docs/operations-and-rbac.md](../../docs/operations-and-rbac.md)，并在 `README.md` 与 `.trellis/spec/index.md` 建立索引。
- **双端 fail-closed RBAC**（Worker `edge/cf_worker/src/index.js` + Python `src/ody_adapters/auth/{roles,api_token,cf_access,discord_oauth_cached,local_auth}.py` + `src/ody_runtime/api/app.py`）：
  - 保留对外多租户数据隔离与 4 种鉴权模式；新增 `ADMIN_EMAILS` / `ADMIN_USER_IDS` / `ADMIN_ROLE_IDS` / `ADMIN_API_TOKEN` / `API_TOKEN_IS_ADMIN`（默认 `false`）授予 `roles: ["admin"]`。
  - 非管理员对 `GET/PUT /v1/sync/config`、`POST /v1/sync/trigger`、`GET /v1/admin/status`、`POST /v1/admin/alert/test`、`GET/PATCH/DELETE /v1/admin/banners*`、`GET /v1/data/export?scope=all|index|banners`、含 `sync_config`/`banners` 的 `POST /v1/data/import` 一律返回 `403 Forbidden`。
  - 普通用户 `POST /v1/banner/apply` 落 `status="pending"` 待审；管理员可审核通过/驳回/删除。
  - `GET /v1/meta/config` 对非管理员剔除 `sync_enabled`、`sync_token_configured`、`alert_webhook_configured`、`heartbeat_configured`。
- **实时检测与报警**（`edge/cf_worker/src/alerts.js` + `sync.js`）：
  - 支持 `ALERT_WEBHOOK_URL`（Discord Webhook / Telegram Bot / 飞书 / 通用 JSON POST）与 `HEARTBEAT_URL`（dead-man's switch，失败对 `hc-ping.com` 自动加 `/fail`），均走 Secret 不入 Git。
  - 支持 `401`/`403`/`1015`/非 `429` 错误/可选 `429`/超 `stale_alert_hours` 告警、`alert_cooldown_minutes` 防刷屏、恢复通知与 `consecutive_failures` 追踪。
- **前端同构门控**（`auth.js`、`api/index.js`、`AppSidebar.vue`、`DataTransferModal.vue`、`SyncConfigModal.vue`）：
  - 仅管理员可见「同步与系统」与「全站数据」；新增健康/Webhook/心跳状态灯、告警参数、测试告警按钮及 Banner 审核队列。
- **契约同步**：更新 `src/ody_runtime/api/contracts.py` 并重新生成 `contracts/api.openapi.json`。

- **真实 Cloudflare 边缘 `13:30` Cron 实测通过**（Worker `6925db73-df61-4b9c-909f-96e67182173e`，无代理直连 Discord）：`last_run_at=2026-12-29T05:30:30.423Z`、`active_synced=48`、`archived_synced=50`、`channels_checked=["1233691226507575367","1234521076919308348"]`（自动轮转至下 2 频道）、`errors=[]`、`rate_limited=false`、`alert_state={consecutive_failures:0, is_failing:false}`、`next_run_in_minutes=399`（`2026-12-29T12:09:30.423Z`）；远端 D1 累计 `threads=823`（自 `658` 起 `+165`）、`authors=602`（自 `468` 起 `+134`）。
- **双角色无头 CDP 审计**：`totalChecks: 16, failures: 0, httpErrors: 0, consoleErrors: 0, externalForbidden: 0`（已验证管理员态可见「健康/Webhook/心跳」灯与管理表单，普通成员态彻底隐藏「同步与系统」）。
- **UI 上游风格对齐已完成**：`SyncConfigModal`、`DataTransferModal`、`PreferencesModal`、`BooklistPickerModal`、`BooklistView`、`CollectionsView` 已全部回贴原上游 `027c3ec` `main.css` 组件类与 `<Transition name="modal">` / `<Transition name="modal-card">` 动效（移除自造胶囊徽章与杂乱框线，`MainView` 产物体积由 `108.77 kB` 降至 `102.97 kB`），双角色 CDP 审计 `16/16` 全绿且已逐张目视核验。

### 2. Secret 清理与真实 Discord API 联调修复
- 已写入规范 Secret `DISCORD_TOKEN` 并删除历史误名 Secret；`wrangler secret list` 仅余 `DISCORD_TOKEN:secret_text`。
- 实测确认当前令牌为 User Token（`/users/@me` 返回 `200`, `bot=false`），而 `/guilds/{gid}/threads/active` 对 User Token 恒返回 `403 code 20002`（「只有机器人可以使用此端点」）。
- 已修复 `edge/cf_worker/src/sync.js` 与 `src/ody_adapters/source/discord_rest.py` + `src/ody_runtime/roles/discover.py`：
  - User Token 模式（及 Bot 模式遇 `403/20002` 时）自动走 `/channels/{cid}/threads/search?archived=false&sort_by=last_message_time&sort_order=desc&limit=...`，零 403 报错。
  - 直接复用响应内 `first_messages`（零额外请求）补齐 `first_message_content`、`first_message_excerpt`、`reaction_count` 与 `authors`（含 `display_name`/`avatar_url`）；仅在缺失 `first_message` 且显式开启 `fetch_starter_message` 时单查首楼并透传 `429 Retry-After`。
  - `last_active_at` 改为按 `last_message_id` Snowflake 与 `archive_timestamp`/`created_at` 取真实最大值（`Date.parse` 比较，兼容 `+00:00` 与 `Z`）。
  - `reply_count` 取 `MAX(message_count, total_message_sent)`。
  - 频道缺少 `name` 或 `available_tags` 时一次性补齐 `/channels/{cid}` 标签字典，避免落入裸 tag ID。
  - `GET /v1/sync/config` 新增 `progress` 汇总并在 `SyncConfigModal.vue` 展示（白名单/已巡检/回溯中/已完成）及错误摘要。
- 修正 `PreferencesModal.vue`、`DataTransferModal.vue` `aria-label="关闭"` 与 `tests/ui_audit/cdp_audit.mjs` 关窗选择器及 Chrome 退出竞态。

### 2. 验证结果
- `just check-edge`：**8 passed, 0 failed**。
- `just lint`：**All checks passed**。
- `just test`：**35 passed, 1 skipped**（仅 live Postgres 按环境跳过）。
- `just web-build`：**built in 1.92s**。
- Worker 部署：`d9d5908b-05c3-4753-b18a-c317adb43aef`，绑定 `odysseia-indexer.zhaoyuecst.us.ci`（CF Access fail-closed 实测重定向登录页）与 `*/30 * * * *` Cron。
- 真实 Discord → 远端 D1 首轮同步实测：`active_synced=50`、`archived_synced=50`、`channels_checked=["1134717476505137215","1134822069222264874"]`、`errors=[]`、`rate_limited=false`、`next_run_in_minutes=385`；`threads` `658→741`（excerpt/reactions 741/741）、`authors` `468→536`、`thread_fts=741`。
- 无头 CDP 多视口 UI 审计：`totalChecks: 14, failures: 0, httpErrors: 0, consoleErrors: 0, externalForbidden: 0`；已目视核验 `desktop-1440__sync-config.png`、`desktop-1440__search.png`、`desktop-1440__detail.png`、`desktop-1440__preferences.png`、`desktop-1440__data-transfer.png`、`mobile-390__search.png`、`mobile-390__mobile-drawer.png` 均无遮挡、无裁切、无重叠。

---

## 三、后续待办（均非阻塞）

### [P0 · 安全建议] 1. 轮换已在会话中明文出现过的 Discord Token
- 本轮已加密写入 Cloudflare Secret 并清除误名项，未写入 Git；因该 Token 曾在聊天明文出现且曾误填为 Secret 名，建议后续方便时在 Discord 改密/重置并重新执行 `npx wrangler secret put DISCORD_TOKEN`。

### [P1 · 可选] 2. 远端 D1 12 个已剔除频道的 49 条旧帖软删除
- 当前 2 服 / 16 频道白名单已在远端 D1 `sync_config` 生效（其中剔除的 12 频道旧帖占 49 条，当前仍 `is_deleted=0`）。如需在搜索结果隐藏，可执行：
  ```bash
  cd /home/jiozhaoyue/Repo/Github-repo/jiozhaoyue-fork/Odysseia-Forum/edge/cf_worker
  npx wrangler d1 execute odysseia-index --remote --command "UPDATE threads SET is_deleted = 1 WHERE channel_id IN ('1399019985460002958','1454734364679209042','1381148770351452170','1374594860316885054','1374491950161330277','1478612181791805532','1478602759824605184','1478601598988058784','1478601323007184977','1478612260929802352','1475904480255021086','1512412299460214896');"
  ```

### [P2 · 后续观察] 3. 观察下一个到期窗口（`2026-12-29T12:09:30Z` 后首个 `*/30` Cron）；如需主动告警与死信心跳，按 [docs/operations-and-rbac.md](../../docs/operations-and-rbac.md) 配置 `ALERT_WEBHOOK_URL` 与 `HEARTBEAT_URL` Secret。
### [P2 · 安全提示] 4. GitHub push 提示默认分支存在 38 条历史 Dependabot 漏洞告警（3 critical, 13 high, 18 moderate, 4 low），本轮未改动依赖。
### [P2 · 仓外遗留] 5. `cross-ops-repo` 本地变更待按需提交推送（未在本轮触碰）
