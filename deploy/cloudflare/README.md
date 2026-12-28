# 形态 B：混合云免费公网 24h（Cloudflare Pages + Workers + D1 + R2 + Access）

1. **创建免费 D1 与 R2**：
   ```bash
   wrangler d1 create odysseia-index
   wrangler d1 execute odysseia-index --file=edge/cf_worker/schema.sql
   wrangler r2 bucket create odysseia-covers
   ```
2. **填写 [wrangler.toml](../../edge/cf_worker/wrangler.toml)** 中的 `database_id`、`FRONTEND_ORIGIN`、`AUTH_MODE`（推荐 `cf_access`；或 `api_token` / `discord_oauth_cached`）。
3. **部署边缘 Worker API**：
   ```bash
   cd edge/cf_worker && wrangler deploy
   # 如选用 api_token 模式：
   wrangler secret put API_TOKEN
   ```
4. **构建并部署 `webpage/` 到 Cloudflare Pages**：
   ```bash
   cd webpage
   VITE_API_BASE=https://<worker>.workers.dev/v1 VITE_AUTH_MODE=cf_access npm run build
   wrangler pages deploy dist --project-name odysseia-index
   ```
5. **配置 Zero Trust Access（免费 50 用户）**：为 Pages 与 Worker 绑定同一条邮箱 OTP / GitHub / Google 策略。
6. **端侧定时增量推送（受 `sync.d1_daily_write_budget=70000` 保护）**：
   ```bash
   ODY_CF_ACCOUNT_ID=... ODY_CF_D1_DATABASE_ID=... ODY_CF_API_TOKEN=... just push-d1
   ```
