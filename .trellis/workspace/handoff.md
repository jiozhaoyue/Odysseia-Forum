# Odysseia-Forum 生产上线与未完成项交接清单

- **交接时间**：2026-12-29（Asia/Taipei）
- **仓库路径**：`/home/jiozhaoyue/Repo/Github-repo/jiozhaoyue-fork/Odysseia-Forum`
- **唯一主分支**：`main`
- **生产域名**：`https://odysseia-indexer.zhaoyuecst.us.ci`
- **整体状态**：**生产同步尚未部署闭环**。云端 Worker / D1 / Access / R2 / 本地全量库 / Google Drive / `.trellis` Spec 及远端 D1 16 频道白名单均已落盘；**Discord Token 尚未获取、尚未写入 Cloudflare Secret，线上同步尚未实测跑通**。

---

## 一、全部未完成项（按阻塞优先级排序）

### [P0 · 核心阻塞] 1. Discord Token 尚未获取、尚未写入 Cloudflare Secret
- **实测现状**：`npx wrangler secret list` 返回 `[]`，生产环境无 `DISCORD_TOKEN`，Cron 唤醒无法拉取任何 Discord 数据，生产同步尚未真正跑通。
- **获取方式**：
  - **User Token（默认推荐，`auth_prefix=""`）**：浏览器登录网页版 Discord → 进入目标服务器 → `F12` → **Network** → 过滤 `api/v10` → 点开任意请求 → **Request Headers** 复制 `authorization` 整串（不要带 `Bot `）。
  - **Bot Token（仅限有加 Bot 权限时）**：Discord Developer Portal → 应用 → **Bot** → **Reset Token**，并把 D1 `sync_config.auth_prefix` 改为 `"Bot"`。
- **写入命令**：
  ```bash
  cd /home/jiozhaoyue/Repo/Github-repo/jiozhaoyue-fork/Odysseia-Forum/edge/cf_worker
  npx wrangler secret put DISCORD_TOKEN
  ```
- **验收标准**：`npx wrangler secret list` 显示包含 `DISCORD_TOKEN`。

### [P0 · 核心阻塞] 2. 生产首轮同步尚未触发与端到端验收
- **现状**：因缺 `DISCORD_TOKEN`，尚未验证真实 Discord API 拉取、D1 增量写入、随机间隔调度与 429 退避，**不能算部署完成**。
- **验收步骤**（写入 Token 后）：
  1. 浏览器登录 `https://odysseia-indexer.zhaoyuecst.us.ci` 通过 Cloudflare Access（放行邮箱 `jiozhaoyue@proton.me`）。
  2. 触发 `POST https://odysseia-indexer.zhaoyuecst.us.ci/v1/sync/trigger?force=1`。
  3. 校验 `GET /v1/health` 与 D1：
     - `thread_count` 从基线 `658` 正常增长；
     - `sync_config.next_run_after_ms` 更新为当前时间 + `[180, 420]` 分钟随机值；
     - 轮转频道的 `channels.archive_before_ts` 游标推进；
     - 无 `401 Unauthorized` 或持续 `429`。

### [P1 · 可选清理] 3. 远端 D1 种子库中已剔除的 12 个频道旧帖（49 条）尚未软删除
- **现状**：2 服务器 / 16 频道白名单已实时写入远端 D1 `sync_config`（`updated_at: 2026-12-29 00:28:12`），后续增量同步不会再拉取被剔除的 12 个频道；但此前导入 `d1-seed.sql` 时这 12 个频道的 49 条旧帖仍在 `threads` 表中（保留 16 频道占 609 条）。
- **如需在搜索中隐藏，执行**：
  ```bash
  cd /home/jiozhaoyue/Repo/Github-repo/jiozhaoyue-fork/Odysseia-Forum/edge/cf_worker
  npx wrangler d1 execute odysseia-index --remote --command "UPDATE threads SET is_deleted = 1 WHERE channel_id IN ('1399019985460002958','1454734364679209042','1381148770351452170','1374594860316885054','1374491950161330277','1478612181791805532','1478602759824605184','1478601598988058784','1478601323007184977','1478612260929802352','1475904480255021086','1512412299460214896');"
  ```

### [P1 · 本地 CLI] 4. `src/ody_runtime/bootstrap.py` 尚未接入 `ODY_DISCORD_AUTH_PREFIX`
- **现状**：`src/ody_adapters/source/discord_rest.py` 已支持自定义 `auth_prefix`，但 `src/ody_runtime/bootstrap.py` 构造客户端时仍传默认 `"Bot"`。
- **影响**：云端 Worker 不受影响；仅本地用 User Token 跑 `capture-thread` 定点抓单帖时会因多拼 `Bot ` 报 401。
- **待办**：在 `src/ody_runtime/bootstrap.py` 读取 `os.getenv("ODY_DISCORD_AUTH_PREFIX", "Bot")` 并补单测推 `main`。

### [P2 · 运维仓收尾] 5. `cross-ops-repo` 本地变更尚未提交推送
- **现状**：`cross-ops-repo/hosts/cachyos-xt9060/jiozhaoyue.toml` 已在本地磁盘写入 `tavern-authoring` 互联组与 `maintained_repos`，尚在脏工作区未提交推送。

---

## 二、已锁定架构红线与已完成项

### 硬性红线（不得回退）
- **单分支**：仅维护 `main`（旧分支 `feat/local-offline-index`、旧仓 `odysseia-crawler` 本地+GitHub、旧 `/mnt/S770M/Derived/odysseia/` 均已清理）。
- **三层边界**：云端 D1 只存轻索引 + FTS5 + 元数据 + `sync_config`（绝不塞 155 万楼层/不分片 D1）；本地全量 11 表 SQLite 位于 `/mnt/S770M/Derived/odysseia-v2/db/odysseia.db`（686 MB，1,549,246 条消息 1:1 校验），后续全量抓帖仅按需 `capture-thread`；纯文本归档进 `archive/odysseia/`（4.0 MB）和 `gd:Project-Tavern/Archive/odysseia/`。
- **数据源与配置**：仅走官方 Discord API（支持 User/Bot 双模式），严禁碰社区第三方站；严禁硬编码同步参数（全由 D1 `sync_config` 热更新）；Token 严禁进 Git 或落盘。

### 已完成核验记录
- **Cloudflare Worker**：`https://odysseia-indexer.zhaoyuecst.us.ci`（Version `7aa23167-5e72-405d-a534-4c4acb7df83a`，Cron `*/30 * * * *`，受 D1 `next_run_after_ms` 门控）。
- **Cloudflare Access**：Team Domain `withered-fog-ac29.cloudflareaccess.com`，AUD `5532eb3a11588fa39b6ed3d369f274edd1fc284893df366e342b5157b0afc4b3`，放行 `jiozhaoyue@proton.me`。
- **远端 D1 `odysseia-index`**（`48d5e9b4-9e0a-427f-bcd9-f35934b470c6`，12.45 MB / 500 MB，22 张表）：已导入 `d1-seed.sql`，且**已实时写入下方 2 服务器 / 16 频道白名单**。
- **R2 存储桶**：`odysseia-covers`（`COVERS` binding）。
- **Spec 与单测**：`.trellis/spec/index.md`、`.trellis/spec/architecture-and-sync.md` 已落盘；`just lint` / `just check-edge` / `just test`（30 passed, 1 skipped）全绿。

---

## 三、已写入远端 D1 的最终频道白名单（2 服务器 / 16 保留 / 12 剔除）

- **服务器 1（主服 `1134557553011998840`，保留 10 个）**：
  - `1134822069222264874` `🪓︱预设ᴾʳᵉˢᵉᵗ＆破限ᴶᴮ`
  - `1240569535472472126` `🔧︱酒馆插件及脚本区`
  - `1134717476505137215` `💟︱教程分享`
  - `1374481342825238821` `🕺︱男性向`
  - `1233691226507575367` `📕︱世界书`
  - `1376208053212545107` `🔨丨制卡工具区`
  - `1288293075101290536` `🧩︱类酒馆与agent项目区`
  - `1374491326308946071` `🌏︱全性向`
  - `1374474903981527082` `😇︱纯净区`
  - `1234521076919308348` `👑｜酒馆美化`
- **服务器 2（卡区分服 `1380075940285124724`，保留 6 个：男性向 3 + 纯净 3）**：
  - `1478601664838766723` `✨丨轻前端•美化`（男性向）
  - `1478601254312874024` `📄丨纯文字`（男性向）
  - `1478612237869519021` `🛠️丨重前端•独立前端`（男性向）
  - `1478611667171672199` `✨丨轻前端•美化`（纯净/一般向）
  - `1470396757081985189` `📄丨纯文字`（纯净/一般向）
  - `1470396509450408071` `🛠️丨重前端•独立前端`（纯净/一般向）
- **已剔除（12 个）**：主服新闻区 `1399019985460002958`、公益站 `1454734364679209042`、混沌区 `1381148770351452170`、深渊区 `1374594860316885054`、其他区 `1374491950161330277`；分服全性向 `1478612181791805532` / `1478602759824605184`、女性向/BL `1478601598988058784` / `1478601323007184977` / `1478612260929802352`、深渊区 `1475904480255021086`、神人区 `1512412299460214896`。
- **同步节奏默认值（热可调）**：`min_interval_minutes=180`、`max_interval_minutes=420`、`channels_per_run=2`、`threads_per_channel=25`、`include_active_threads=1`、`backfill_archived=1`、`sync_images=0`。
