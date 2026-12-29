# Odysseia Indexer 运维、多租户权限（RBAC）、参数配置与实时报警手册

本文档覆盖 Cloudflare Workers 边缘版（`edge/cf_worker/`）与自建 FastAPI 版（`src/ody_runtime/`）共享的部署配置、多用户/多租户权限矩阵、同构前端后台用法以及实时监控与报警接入方式。

- **API 唯一契约真源**：[contracts/api.openapi.json](../contracts/api.openapi.json)
- **逻辑表结构真源**：[contracts/schema.logical.json](../contracts/schema.logical.json)
- **架构设计 RFC**：[docs/rfcs/headless-indexer-architecture.md](rfcs/headless-indexer-architecture.md)

---

## 一、三层参数真源（零硬编码）

| 层级 | Cloudflare Worker 落点 | 自建 FastAPI 落点 | 作用与修改方式 |
|---|---|---|---|
| **1. 密钥（绝不入 Git）** | `wrangler secret put <NAME>` | 环境变量 | `DISCORD_TOKEN`、`ALERT_WEBHOOK_URL`、`HEARTBEAT_URL`、`API_TOKEN`、`ADMIN_API_TOKEN`、`JWT_SECRET`、`BOT_TOKEN` |
| **2. 部署与鉴权策略** | `edge/cf_worker/wrangler.toml` `[vars]` | `config/profiles/{stealth,balanced,fast}.toml` → `$ODY_CONFIG_FILE` → `ODY_*` | `AUTH_MODE`、`ALLOWED_EMAILS`、`ADMIN_EMAILS`、`ADMIN_USER_IDS`、`ADMIN_ROLE_IDS`、`API_TOKEN_IS_ADMIN`、`CF_ACCESS_*` |
| **3. 运行期业务与爬虫参数** | D1 `sync_config` 表 | SQLite `sync_config` 表 | 抓取间隔抖动区间、每轮频道数、每频道条数、服务器/频道白名单、`auth_prefix`、`api_base`、UCB1 权重、候选池、标签上限、图片刷新冷却、告警开关/冷却/超时阈值（**免重新部署，网页端热更新**） |

### 常用 Secret 配置命令（Cloudflare Worker）

```bash
cd edge/cf_worker

# 1. Discord 抓取令牌（User Token 对应 auth_prefix=""；Bot Token 对应 auth_prefix="Bot"）
npx wrangler secret put DISCORD_TOKEN

# 2. 主动告警 Webhook（自动识别 Discord Webhook / Telegram Bot API / 飞书 / 通用 JSON POST）
npx wrangler secret put ALERT_WEBHOOK_URL

# 3. 死信心跳 URL（如 Healthchecks.io ping URL；Cron 正常执行后 GET，失败加 /fail）
npx wrangler secret put HEARTBEAT_URL

# 4. 可选：多用户 Discord OAuth 模式密钥
npx wrangler secret put JWT_SECRET
npx wrangler secret put BOT_TOKEN

# 5. 可选：api_token 模式（管理员与普通成员令牌分离）
npx wrangler secret put ADMIN_API_TOKEN
npx wrangler secret put API_TOKEN
```

> Telegram Bot API 形式示例：`https://api.telegram.org/bot<TOKEN>/sendMessage?chat_id=<CHAT_ID>`（或另设 `[vars]` `ALERT_TELEGRAM_CHAT_ID`）。

---

## 二、多用户 / 对外多租户与 RBAC 权限矩阵

系统**保持对外多租户架构**：所有个人表（`booklists`、`user_collections`、`thread_follows`、`user_search_preferences`、`user_update_preferences`）均按 `principal.subject` 隔离。

### 支持的鉴权模式（`AUTH_MODE` / `auth.adapter`）

| 模式 | 适用场景 | 管理员 `roles: ["admin"]` 判定规则（默认 fail-closed） |
|---|---|---|
| `cf_access` | 私有/团队（单邮箱或多邮箱白名单 `ALLOWED_EMAILS`） | `email ∈ ADMIN_EMAILS` 或 `sub ∈ ADMIN_USER_IDS` |
| `discord_oauth_cached` | 对外多租户社区（JWT + TTL 角色缓存防 429） | `uid ∈ ADMIN_USER_IDS` 或 Discord 角色命中 `ADMIN_ROLE_IDS` |
| `api_token` | 脚本/本地联调 | 命中 `ADMIN_API_TOKEN`；若未设 `ADMIN_API_TOKEN`，仅在显式 `API_TOKEN_IS_ADMIN=true` 时授予 |
| `local_auth`（仅 FastAPI） | 单机无云密码登录 | `sub ∈ ODY_ADMIN_USER_IDS`，或 `sub == "owner"` 且 `ODY_LOCAL_OWNER_IS_ADMIN != "false"` |

### 权限矩阵（后端硬拦截 `403 Forbidden`，前端按 `auth.isAdmin` 隐入口）

| 接口 / 能力 | 普通成员 | 管理员 (`admin`) |
|---|---|---|
| `/v1/search`、`/v1/threads/*`、`/v1/meta/channels`、`/v1/meta/tags`、`/v1/archive/*`、`/v1/cards`、`/v1/reviews`、`/v1/shortlist` | 允许 | 允许 |
| `/v1/booklist/*`、`/v1/collections*`、`/v1/follows*`、`/v1/preferences`、`/v1/update-preferences*` | 仅限本人数据 | 仅限本人数据 |
| `/v1/banner/list` | 仅返回已通过 (`approved`) | 仅返回已通过 (`approved`) |
| `POST /v1/banner/apply` | 写入 `status="pending"` 待审 | 直接 `status="approved"` |
| `GET /v1/meta/config` | 仅公共站点/排序/UI 参数 | 额外含 `sync_enabled`、`sync_token_configured`、`alert_webhook_configured`、`heartbeat_configured` |
| `GET /v1/data/export` | 仅 `personal`/`booklists`/`collections`/`follows`/`preferences`（禁 `all`/`index`/`banners`） | 全部范围（含非敏感 `sync_config` 与 `banners`） |
| `POST /v1/data/import` | 仅个人数据；含 `sync_config`/`banners` 直接 `403` | 全部范围 |
| `GET / PUT /v1/sync/config` | **`403 Forbidden`** | 允许 |
| `POST /v1/sync/trigger` | **`403 Forbidden`** | 允许（FastAPI 无头只读端返回提示，Worker 端实跑） |
| `GET /v1/admin/status` | **`403 Forbidden`** | 允许 |
| `POST /v1/admin/alert/test` | **`403 Forbidden`** | 允许 |
| `GET /v1/admin/banners`、`PATCH/DELETE /v1/admin/banners/{id}` | **`403 Forbidden`** | 允许 |

---

## 三、同一套前端管理两端后端

`webpage/` 为唯一 Vue 3 基座，同时兼容 Cloudflare Worker 与 FastAPI：
1. 登录态从 `GET /v1/auth/me` 拉取 `principal.roles`，存入 `auth.isAdmin`；
2. 仅管理员在侧边栏看到「同步与系统」（打开 `SyncConfigModal.vue`）及在数据弹窗看到「全站数据」导出按钮；
3. 在「同步与系统」中可热改全部抓取策略、频道/服务器白名单、`auth_prefix`、`api_base`（可切自建出口代理）、UCB1 权重、图片刷新限额、告警开关/冷却/超时阈值，查看实时健康状态灯与回溯进度、一键「发送测试告警」、一键「立即同步一次」、审核 Banner 申请队列。

---

## 四、实时检测与报警机制

1. **同步内建状态判定（`edge/cf_worker/src/alerts.js`）**：
   - 在 `last_result_json.alert_state` 持久化 `consecutive_failures`、`last_success_at`、`is_failing`、`last_alert_at`、`last_alert_key`、`last_error_summary`。
   - **告警触发条件**：
     - 关键故障（立刻触发）：`401`（Token 失效）、`403` / `1015`（权限丧失或出口被拦）；
     - 同步异常：非 `429` 错误；
     - 可选限流提醒：`alert_on_429=true` 且触发 `429` 退避；
     - 超时未成功：`now - last_success_at > stale_alert_hours`（默认 `14h`）；
     - **恢复通知**：从 `is_failing=true` 恢复为 `false` 时自动推送 1 条恢复消息。
   - **防刷屏冷却**：同类错误受 `alert_cooldown_minutes`（默认 `60` 分钟）限制；错误类型变化立即突破冷却上报。
2. **外部死信监控（Dead-man's Switch）**：
   - 若 Cloudflare Cron 本身停摆，Worker 内逻辑无法触发告警；配置 `HEARTBEAT_URL` 后，每次 Cron 成功执行即 `GET` 一次心跳（失败对 `hc-ping.com` 自动请求 `/fail`），由外部监控超时告警。
3. **排障实时日志**：
   - `cd edge/cf_worker && npx wrangler tail odysseia-indexer --format json`
   - 若 CF 共享出口对 Discord 触发 `403`/`1015`，可在「同步与系统」把 `api_base` 切至自建出口代理，无需重新部署。
