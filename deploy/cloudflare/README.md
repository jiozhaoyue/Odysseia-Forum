# 形态 B：单域名混合云免费公网 24h（Workers Static Assets + D1 + R2 + Access）

已通过单一 Worker（`edge/cf_worker/`）同时托管 `webpage/dist` 静态前端与 `/v1/*` 同源 API，零 CORS 暴露、零 Discord 429 放大。

## 资源与绑定（见 [wrangler.toml](../../edge/cf_worker/wrangler.toml)）

- **D1 数据库**：`odysseia-index`（`48d5e9b4-9e0a-427f-bcd9-f35934b470c6`），含 `channels`/`authors`/`threads`/`thread_tags`/`thread_fts` 及全部个人与社区表（`booklists`/`booklist_items`/`user_collections`/`thread_follows`/`user_search_preferences`/`user_update_preferences`/`banner_items`）。
- **R2 存储桶**：`odysseia-covers`（`COVERS` 绑定，用于压缩 WebP 缩略封面）。
- **Workers Static Assets**：`../../webpage/dist`（`run_worker_first = true`，所有 HTML/JS/API 统一先过鉴权）。

## 启用仅本人可见的 Cloudflare Access（Zero Trust）

`edge/cf_worker/src/index.js` 默认 `AUTH_MODE = "cf_access"` 且**严格 fail-closed**：在未配置 `CF_ACCESS_TEAM_DOMAIN` 与 `CF_ACCESS_AUD` 前，所有非 `/v1/health` 请求（含前端页面）均返回 `401`。

1. 登录 Cloudflare Zero Trust 控制台 → **Settings → Custom Pages / Team Domain**，记录 `<team>.cloudflareaccess.com`。
2. **Access → Applications → Add an application → Self-hosted**，填入你的 Worker 域名（或自定义域名），策略选择 `Allow` + `Emails` = `jiozhaoyue@proton.me`。
3. 复制该应用的 **Application Audience (AUD) Tag**。
4. 更新 `edge/cf_worker/wrangler.toml` 中的 `CF_ACCESS_TEAM_DOMAIN` 与 `CF_ACCESS_AUD`，重新执行：
   ```bash
   cd edge/cf_worker && wrangler deploy
   ```

## 数据导入与日常同步

```bash
# 从只读外部快照导入本机规范 SQLite（代码与数据硬分离）
ODY_DATA_ROOT=/mnt/S770M/Derived/odysseia-v2 just import-snapshot /mnt/S770M/Derived/odysseia/ody.sqlite3

# 全量导出 SQL 种子并一次性导入远程 D1（含 FTS5 触发器）
ODY_DATA_ROOT=/mnt/S770M/Derived/odysseia-v2 .venv/bin/python -m ody_runtime --profile balanced export-d1-sql --output /mnt/S770M/Derived/odysseia-v2/d1-seed.sql
cd edge/cf_worker && wrangler d1 execute odysseia-index --remote --yes --file=/mnt/S770M/Derived/odysseia-v2/d1-seed.sql

# 增量推送（受 sync.d1_daily_write_budget=70000 保护）
ODY_CF_ACCOUNT_ID=... ODY_CF_D1_DATABASE_ID=48d5e9b4-9e0a-427f-bcd9-f35934b470c6 ODY_CF_API_TOKEN=... just push-d1
```
