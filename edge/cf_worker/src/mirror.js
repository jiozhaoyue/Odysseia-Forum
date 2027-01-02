/**
 * Bidirectional cloud-local lightweight index mirror, structured event whitelist,
 * guild/category/channel tree hydration, and stateless crawl task lease queue.
 * Strictly stores lightweight index + coverage metadata ONLY (never thread_messages).
 */

import { asStrList, nowIso, safeJsonParse, tokenizeQuery } from "./helpers.js";

export const DEFAULT_RECORD_TYPES = [
  { code: "BOT_PROTECT_GATE", category: "protection", label_zh: "受机器人保护", label_en: "Bot protected", severity: "info", retryable: 0, description: "帖子包含机器人保护或 /下载 交互入口" },
  { code: "BOT_PROTECT_REPLY_REQUIRED", category: "protection", label_zh: "需回复后调机器人", label_en: "Reply required before bot", severity: "warn", retryable: 0, description: "需先回复帖子再调用下载机器人" },
  { code: "BOT_PROTECT_CONSENT_REQUIRED", category: "protection", label_zh: "需同意协议", label_en: "Consent required", severity: "warn", retryable: 0, description: "需要同意规则/协议后才能领取资源" },
  { code: "BOT_PROTECT_QUOTA_HIT", category: "protection", label_zh: "机器人每日上限", label_en: "Bot daily quota hit", severity: "warn", retryable: 0, description: "机器人反馈今日额度已用完，触发整轮熔断" },
  { code: "BOT_PROTECT_NO_PANEL", category: "protection", label_zh: "无下载面板", label_en: "No download panel", severity: "info", retryable: 0, description: "未返回版本下拉框或下载菜单" },
  { code: "BOT_PROTECT_NO_RESOURCE", category: "protection", label_zh: "机器人无资源登记", label_en: "No bot resource", severity: "info", retryable: 0, description: "机器人未登记该帖可下载资源" },
  { code: "BOT_PROTECT_NO_URL", category: "protection", label_zh: "未返回直链", label_en: "No direct URL", severity: "warn", retryable: 1, description: "已选版本但未获得直链" },
  { code: "BOT_PROTECT_PROBE_OK", category: "protection", label_zh: "只读探针成功", label_en: "Probe succeeded", severity: "info", retryable: 0, description: "0 额度只读下拉框探测成功" },
  { code: "BOT_PROTECT_CMD_TIMEOUT", category: "protection", label_zh: "机器人交互超时", label_en: "Bot command timeout", severity: "error", retryable: 1, description: "命令提交失败或等待网关交互超时" },
  { code: "CAPTCHA_OR_VERIFICATION_GATE", category: "protection", label_zh: "需验证/身份组门槛", label_en: "Verification gate", severity: "warn", retryable: 0, description: "存在人机验证或身份组解锁提示" },
  { code: "ACCESS_FORBIDDEN_403", category: "access", label_zh: "403 无权限跳过", label_en: "Forbidden 403", severity: "warn", retryable: 0, description: "HTTP 403 权限不足，永久标记跳过" },
  { code: "USER_TOKEN_ENDPOINT_UNSUPPORTED", category: "access", label_zh: "用户令牌不支持端点", label_en: "User token unsupported", severity: "info", retryable: 0, description: "HTTP 403 code 20002，改走 User Token 兼容端点" },
  { code: "TARGET_NOT_FOUND_404", category: "access", label_zh: "目标 404 不存在", label_en: "Not found 404", severity: "warn", retryable: 0, description: "确定 404" },
  { code: "ACCESS_SKIPPED_CACHED", category: "access", label_zh: "命中阻断缓存跳过", label_en: "Skipped by cached block", severity: "info", retryable: 0, description: "命中本地/云端 403 或 404 缓存跳过请求" },
  { code: "GUILD_CHANNELS_SYNCED", category: "crawl", label_zh: "真频道树已同步", label_en: "Guild channels synced", severity: "info", retryable: 0, description: "从 Discord 拉取真实服务器、分类与白名单频道树" },
  { code: "INDEX_DISCOVER_ACTIVE", category: "crawl", label_zh: "发现活跃帖", label_en: "Active threads discovered", severity: "info", retryable: 0, description: "枚举活跃帖子并更新/入队" },
  { code: "INDEX_DISCOVER_ARCHIVED", category: "crawl", label_zh: "发现归档帖", label_en: "Archived threads discovered", severity: "info", retryable: 0, description: "按游标枚举归档帖子并更新/入队" },
  { code: "TARGETED_OP_PIN_START", category: "crawl", label_zh: "定向抓取开始", label_en: "Targeted crawl started", severity: "info", retryable: 0, description: "开始执行 op/pin/bot/linked 定向抓取" },
  { code: "TARGETED_OP_PIN_PAGE", category: "crawl", label_zh: "定向抓取分页", label_en: "Targeted crawl page", severity: "info", retryable: 0, description: "单页拉取并按标签白名单过滤落库" },
  { code: "TARGETED_OP_PIN_DONE", category: "crawl", label_zh: "定向抓取完成", label_en: "Targeted crawl done", severity: "info", retryable: 0, description: "定向全量完成" },
  { code: "TARGETED_OP_PIN_PARTIAL", category: "crawl", label_zh: "定向抓取分段待续", label_en: "Targeted crawl partial", severity: "info", retryable: 1, description: "达到单轮页预算上限，已落游标等待续爬" },
  { code: "TARGETED_OP_PIN_SKIP_UNCHANGED", category: "crawl", label_zh: "水位未变跳过", label_en: "Skipped unchanged", severity: "info", retryable: 0, description: "远端最新消息 ID 未前进，0 请求跳过" },
  { code: "PIN_SYNCED", category: "crawl", label_zh: "标注已同步", label_en: "Pins synced", severity: "info", retryable: 0, description: "已抓取并同步帖子 /pins 标注" },
  { code: "LINKED_MSG_RESOLVED", category: "crawl", label_zh: "顺链消息已补抓", label_en: "Linked message resolved", severity: "info", retryable: 0, description: "通过 ?around= 定位并留存被引用消息" },
  { code: "FULL_THREAD_DONE", category: "crawl", label_zh: "整帖全量完成", label_en: "Full thread done", severity: "info", retryable: 0, description: "整帖全量抓取完成" },
  { code: "REBUILD_SOURCE_MISSING", category: "crawl", label_zh: "重建补档源缺失", label_en: "Rebuild source missing", severity: "warn", retryable: 0, description: "重建帖补档链接失效" },
  { code: "PASSWORD_HINT_DETECTED", category: "crawl", label_zh: "检测到密码提示", label_en: "Password hint detected", severity: "info", retryable: 0, description: "正文或标注包含密码/提取码线索" },
  { code: "EXTERNAL_LINK_ONLY", category: "crawl", label_zh: "外链/网盘线索", label_en: "External link detected", severity: "info", retryable: 0, description: "包含外部网盘或代码仓链接线索" },
  { code: "ATTACHMENT_EXPIRING", category: "crawl", label_zh: "附件链接将过期", label_en: "Attachment expiring", severity: "info", retryable: 0, description: "含签名有效期的附件元数据" },
  { code: "RATE_LIMITED_429", category: "network", label_zh: "429 限流退避", label_en: "Rate limited 429", severity: "warn", retryable: 1, description: "命中 Discord 429 按 Retry-After 退避" },
  { code: "NETWORK_TIMEOUT", category: "network", label_zh: "网络超时", label_en: "Network timeout", severity: "error", retryable: 1, description: "请求超时" },
  { code: "INCOMPLETE_READ", category: "network", label_zh: "响应断流", label_en: "Incomplete read", severity: "error", retryable: 1, description: "响应提前断开" },
  { code: "SYNC_LOCAL_HIT", category: "sync", label_zh: "命中本地镜像", label_en: "Local mirror hit", severity: "info", retryable: 0, description: "本地或云端覆盖索引已满足，节省 Discord 请求" },
  { code: "SYNC_INDEX_PUSHED", category: "sync", label_zh: "索引已推云端", label_en: "Index pushed to cloud", severity: "info", retryable: 0, description: "轻索引/覆盖状态/事件摘要增量推送成功" },
  { code: "SYNC_INDEX_PULLED", category: "sync", label_zh: "索引已拉本机", label_en: "Index pulled from cloud", severity: "info", retryable: 0, description: "云端轻索引/任务增量拉取成功" },
  { code: "SYNC_CONFLICT_MERGED", category: "sync", label_zh: "同步冲突已合并", label_en: "Sync conflict merged", severity: "info", retryable: 0, description: "双向同步按时间戳与覆盖级别无损合并" },
  { code: "SYNC_BUDGET_GUARD_HIT", category: "sync", label_zh: "D1 写入预算触发", label_en: "D1 budget guard hit", severity: "warn", retryable: 1, description: "当日 D1 写入触及安全上限" },
  { code: "RECORD_TYPE_AUTO_ADDED", category: "system", label_zh: "白名单类型已自动新增", label_en: "Record type auto-added", severity: "info", retryable: 0, description: "遇到白名单外事件码，已自动登记后再记录" },
];

export function normalizeTypeCode(raw) {
  const code = String(raw || "").trim().toUpperCase().replace(/[^A-Z0-9]+/g, "_").replace(/^_+|_+$/g, "");
  return code || "UNCLASSIFIED_EVENT";
}

export function compareSnowflakes(a, b) {
  const sa = String(a || "").trim();
  const sb = String(b || "").trim();
  if (sa === sb) return 0;
  if (!sa) return -1;
  if (!sb) return 1;
  try {
    const ba = BigInt(sa);
    const bb = BigInt(sb);
    return ba < bb ? -1 : ba > bb ? 1 : 0;
  } catch {
    return sa < sb ? -1 : 1;
  }
}

export function coverageRank(level) {
  const order = { none: 0, meta: 1, op_pin_partial: 2, op_pin_full: 3, full: 4 };
  return order[String(level || "none")] ?? 0;
}

export function mergeCrawlIndexRow(existing, incoming) {
  if (!existing) {
    return {
      thread_id: String(incoming.thread_id || ""),
      guild_id: String(incoming.guild_id || ""),
      channel_id: String(incoming.channel_id || ""),
      coverage_level: String(incoming.coverage_level || "none"),
      last_seen_msg_id: String(incoming.last_seen_msg_id || ""),
      last_message_id_remote: String(incoming.last_message_id_remote || ""),
      op_count: Number(incoming.op_count || 0),
      pin_count: Number(incoming.pin_count || 0),
      bot_count: Number(incoming.bot_count || 0),
      linked_count: Number(incoming.linked_count || 0),
      other_skipped: Number(incoming.other_skipped || 0),
      access_state: String(incoming.access_state || "ok"),
      protection_flags: Array.isArray(incoming.protection_flags)
        ? [...new Set(incoming.protection_flags.map(String).filter(Boolean))].sort()
        : safeJsonParse(incoming.protection_flags_json, []),
      last_event_code: String(incoming.last_event_code || ""),
      source_node: String(incoming.source_node || ""),
      updated_at: String(incoming.updated_at || nowIso()),
    };
  }
  const exFlags = Array.isArray(existing.protection_flags)
    ? existing.protection_flags
    : safeJsonParse(existing.protection_flags_json, []);
  const inFlags = Array.isArray(incoming.protection_flags)
    ? incoming.protection_flags
    : safeJsonParse(incoming.protection_flags_json, []);
  const accPrio = { ok: 0, quota_paused: 1, deleted_404: 2, forbidden_403: 3 };
  const exAcc = String(existing.access_state || "ok");
  const inAcc = String(incoming.access_state || "ok");
  return {
    thread_id: String(incoming.thread_id || existing.thread_id || ""),
    guild_id: String(incoming.guild_id || existing.guild_id || ""),
    channel_id: String(incoming.channel_id || existing.channel_id || ""),
    coverage_level: coverageRank(incoming.coverage_level) >= coverageRank(existing.coverage_level)
      ? String(incoming.coverage_level || "none")
      : String(existing.coverage_level || "none"),
    last_seen_msg_id: compareSnowflakes(incoming.last_seen_msg_id, existing.last_seen_msg_id) >= 0
      ? String(incoming.last_seen_msg_id || "")
      : String(existing.last_seen_msg_id || ""),
    last_message_id_remote: compareSnowflakes(incoming.last_message_id_remote, existing.last_message_id_remote) >= 0
      ? String(incoming.last_message_id_remote || "")
      : String(existing.last_message_id_remote || ""),
    op_count: Math.max(Number(existing.op_count || 0), Number(incoming.op_count || 0)),
    pin_count: Math.max(Number(existing.pin_count || 0), Number(incoming.pin_count || 0)),
    bot_count: Math.max(Number(existing.bot_count || 0), Number(incoming.bot_count || 0)),
    linked_count: Math.max(Number(existing.linked_count || 0), Number(incoming.linked_count || 0)),
    other_skipped: Math.max(Number(existing.other_skipped || 0), Number(incoming.other_skipped || 0)),
    access_state: (accPrio[inAcc] ?? 0) >= (accPrio[exAcc] ?? 0) ? inAcc : exAcc,
    protection_flags: [...new Set([...exFlags, ...inFlags].map(String).filter(Boolean))].sort(),
    last_event_code: String(incoming.last_event_code || existing.last_event_code || ""),
    source_node: String(incoming.source_node || existing.source_node || ""),
    updated_at: String(incoming.updated_at || "") >= String(existing.updated_at || "")
      ? String(incoming.updated_at || nowIso())
      : String(existing.updated_at || nowIso()),
  };
}

let _schemaReady = false;
export async function ensureMirrorSchema(db) {
  if (!db) return;
  if (_schemaReady) return;
  const stmts = [
    `CREATE TABLE IF NOT EXISTS guilds (
      guild_id TEXT PRIMARY KEY,
      name TEXT NOT NULL DEFAULT '',
      icon_url TEXT,
      updated_at TEXT NOT NULL DEFAULT ''
    )`,
    `CREATE TABLE IF NOT EXISTS record_types (
      code TEXT PRIMARY KEY,
      category TEXT NOT NULL DEFAULT 'system',
      label_zh TEXT NOT NULL DEFAULT '',
      label_en TEXT NOT NULL DEFAULT '',
      severity TEXT NOT NULL DEFAULT 'info',
      retryable INTEGER NOT NULL DEFAULT 0,
      description TEXT NOT NULL DEFAULT '',
      schema_hint_json TEXT NOT NULL DEFAULT '{}',
      auto_registered INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL DEFAULT ''
    )`,
    `CREATE TABLE IF NOT EXISTS crawl_events_summary (
      event_id TEXT PRIMARY KEY,
      ts_iso TEXT NOT NULL,
      run_id TEXT NOT NULL DEFAULT '',
      worker_id TEXT NOT NULL DEFAULT '',
      scope TEXT NOT NULL DEFAULT '',
      entity_type TEXT NOT NULL DEFAULT 'thread',
      target_id TEXT NOT NULL DEFAULT '',
      guild_id TEXT NOT NULL DEFAULT '',
      channel_id TEXT NOT NULL DEFAULT '',
      type_code TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'ok',
      http_status INTEGER,
      retry_after_s REAL,
      duration_ms INTEGER,
      counts_json TEXT NOT NULL DEFAULT '{}',
      detail_json TEXT NOT NULL DEFAULT '{}',
      message TEXT NOT NULL DEFAULT ''
    )`,
    `CREATE TABLE IF NOT EXISTS thread_crawl_index (
      thread_id TEXT PRIMARY KEY,
      guild_id TEXT NOT NULL DEFAULT '',
      channel_id TEXT NOT NULL DEFAULT '',
      coverage_level TEXT NOT NULL DEFAULT 'none',
      last_seen_msg_id TEXT NOT NULL DEFAULT '',
      last_message_id_remote TEXT NOT NULL DEFAULT '',
      op_count INTEGER NOT NULL DEFAULT 0,
      pin_count INTEGER NOT NULL DEFAULT 0,
      bot_count INTEGER NOT NULL DEFAULT 0,
      linked_count INTEGER NOT NULL DEFAULT 0,
      other_skipped INTEGER NOT NULL DEFAULT 0,
      access_state TEXT NOT NULL DEFAULT 'ok',
      protection_flags_json TEXT NOT NULL DEFAULT '[]',
      last_event_code TEXT NOT NULL DEFAULT '',
      source_node TEXT NOT NULL DEFAULT '',
      updated_at TEXT NOT NULL DEFAULT ''
    )`,
    `CREATE TABLE IF NOT EXISTS crawl_tasks (
      task_id TEXT PRIMARY KEY,
      dedupe_key TEXT UNIQUE NOT NULL,
      task_kind TEXT NOT NULL DEFAULT 'targeted_op_pin',
      thread_id TEXT NOT NULL DEFAULT '',
      channel_id TEXT NOT NULL DEFAULT '',
      guild_id TEXT NOT NULL DEFAULT '',
      priority INTEGER NOT NULL DEFAULT 5,
      status TEXT NOT NULL DEFAULT 'pending',
      attempts INTEGER NOT NULL DEFAULT 0,
      run_after_ms INTEGER NOT NULL DEFAULT 0,
      lease_owner TEXT,
      lease_until_ms INTEGER NOT NULL DEFAULT 0,
      last_error TEXT NOT NULL DEFAULT '',
      payload_json TEXT NOT NULL DEFAULT '{}',
      created_at TEXT NOT NULL DEFAULT '',
      updated_at TEXT NOT NULL DEFAULT ''
    )`,
  ];
  for (const sql of stmts) {
    await db.prepare(sql).run().catch(() => {});
  }
  const chAlters = [
    "ALTER TABLE channels ADD COLUMN guild_name TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE channels ADD COLUMN parent_id TEXT",
    "ALTER TABLE channels ADD COLUMN category_name TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE channels ADD COLUMN position INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE channels ADD COLUMN is_whitelisted INTEGER NOT NULL DEFAULT 0",
  ];
  for (const ddl of chAlters) {
    await db.prepare(ddl).run().catch(() => {});
  }
  const ts = nowIso();
  const seedBatch = DEFAULT_RECORD_TYPES.map((rt) =>
    db.prepare(
      `INSERT OR IGNORE INTO record_types (
        code, category, label_zh, label_en, severity, retryable, description, schema_hint_json, auto_registered, created_at
      ) VALUES (?, ?, ?, ?, ?, ?, ?, '{}', 0, ?)`,
    ).bind(rt.code, rt.category, rt.label_zh, rt.label_en, rt.severity, rt.retryable, rt.description, ts),
  );
  if (seedBatch.length) {
    await db.batch(seedBatch).catch(() => {});
  }
  _schemaReady = true;
}

export async function ensureRecordType(db, rawCode, meta = {}) {
  const code = normalizeTypeCode(rawCode);
  const existing = await db.prepare("SELECT code FROM record_types WHERE code = ?").bind(code).first().catch(() => null);
  if (existing) return { code, added: false };
  const ts = nowIso();
  const validCat = ["access", "protection", "crawl", "sync", "network", "system"].includes(meta.category)
    ? meta.category
    : "system";
  const validSev = ["info", "warn", "error", "critical"].includes(meta.severity) ? meta.severity : "info";
  await db.prepare(
    `INSERT OR IGNORE INTO record_types (
      code, category, label_zh, label_en, severity, retryable, description, schema_hint_json, auto_registered, created_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)`,
  ).bind(
    code,
    validCat,
    String(meta.label_zh || code),
    String(meta.label_en || code.toLowerCase().replace(/_/g, " ")),
    validSev,
    meta.retryable ? 1 : 0,
    String(meta.description || `Auto-registered record type for ${code}`),
    JSON.stringify(meta.schema_hint || {}),
    ts,
  ).run().catch(() => {});
  if (code !== "RECORD_TYPE_AUTO_ADDED") {
    const eid = `evt-auto-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    await db.prepare(
      `INSERT OR IGNORE INTO crawl_events_summary (
        event_id, ts_iso, run_id, worker_id, scope, entity_type, target_id,
        guild_id, channel_id, type_code, status, detail_json, message
      ) VALUES (?, ?, ?, ?, 'registry', 'sync', ?, '', '', 'RECORD_TYPE_AUTO_ADDED', 'ok', ?, ?)`,
    ).bind(
      eid,
      ts,
      String(meta.run_id || ""),
      String(meta.worker_id || "cf-worker"),
      code,
      JSON.stringify({ category: validCat, severity: validSev }),
      `Auto-registered record type ${code}`,
    ).run().catch(() => {});
  }
  return { code, added: true };
}

export async function recordMirrorEvent(db, evt, maxRows = 5000) {
  const { code } = await ensureRecordType(db, evt.type_code, {
    category: evt.category,
    label_zh: evt.label_zh,
    label_en: evt.label_en,
    severity: evt.severity,
    description: evt.description,
    worker_id: evt.worker_id,
    run_id: evt.run_id,
  });
  const eid = String(evt.event_id || `evt-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`);
  const ts = String(evt.ts_iso || nowIso());
  await db.prepare(
    `INSERT OR REPLACE INTO crawl_events_summary (
      event_id, ts_iso, run_id, worker_id, scope, entity_type, target_id,
      guild_id, channel_id, type_code, status, http_status, retry_after_s,
      duration_ms, counts_json, detail_json, message
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
  ).bind(
    eid,
    ts,
    String(evt.run_id || ""),
    String(evt.worker_id || ""),
    String(evt.scope || ""),
    String(evt.entity_type || "thread"),
    String(evt.target_id || ""),
    String(evt.guild_id || ""),
    String(evt.channel_id || ""),
    code,
    String(evt.status || "ok"),
    evt.http_status ?? null,
    evt.retry_after_s ?? null,
    evt.duration_ms ?? null,
    JSON.stringify(evt.counts || {}),
    JSON.stringify(evt.detail || {}),
    String(evt.message || ""),
  ).run().catch(() => {});

  if (maxRows > 0) {
    await db.prepare(
      `DELETE FROM crawl_events_summary WHERE event_id IN (
        SELECT event_id FROM crawl_events_summary ORDER BY ts_iso DESC LIMIT -1 OFFSET ?
      )`,
    ).bind(maxRows).run().catch(() => {});
  }
}

export async function syncGuildChannelsFromDiscord(env, guildIds, whitelistIds, opts = {}) {
  await ensureMirrorSchema(env.DB);
  const fetchImpl = opts.fetchImpl || fetch;
  const apiBase = String(opts.apiBase || "https://discord.com/api/v10").replace(/\/+$/, "");
  const headers = opts.headers || {};
  const wlSet = new Set(asStrList(whitelistIds));
  const nowStr = nowIso();
  const syncedGuilds = [];
  const syncedChannels = [];
  const errors = [];

  for (const gid of asStrList(guildIds)) {
    try {
      const gResp = await fetchImpl(`${apiBase}/guilds/${encodeURIComponent(gid)}`, { headers });
      let gName = "";
      let iconUrl = null;
      if (gResp.ok) {
        const gData = await gResp.json();
        gName = String(gData?.name || "");
        const icon = String(gData?.icon || "").trim();
        if (icon) {
          const ext = icon.startsWith("a_") ? "gif" : "png";
          iconUrl = `https://cdn.discordapp.com/icons/${gid}/${icon}.${ext}?size=128`;
        }
        await env.DB.prepare(
          `INSERT INTO guilds (guild_id, name, icon_url, updated_at) VALUES (?, ?, ?, ?)
           ON CONFLICT(guild_id) DO UPDATE SET
             name = CASE WHEN excluded.name != '' THEN excluded.name ELSE guilds.name END,
             icon_url = COALESCE(excluded.icon_url, guilds.icon_url),
             updated_at = excluded.updated_at`,
        ).bind(gid, gName, iconUrl, nowStr).run();
        syncedGuilds.push({ guild_id: gid, name: gName, icon_url: iconUrl });
      } else {
        errors.push({ scope: "guild", id: gid, status: gResp.status });
      }

      const cResp = await fetchImpl(`${apiBase}/guilds/${encodeURIComponent(gid)}/channels`, { headers });
      if (!cResp.ok) {
        errors.push({ scope: "guild_channels", id: gid, status: cResp.status });
        continue;
      }
      const rawList = await cResp.json();
      const items = Array.isArray(rawList) ? rawList : [];
      const catMap = new Map();
      for (const ch of items) {
        if (Number(ch?.type || 0) === 4 && ch?.id) {
          catMap.set(String(ch.id), String(ch.name || ""));
        }
      }
      for (const ch of items) {
        const chType = Number(ch?.type || 0);
        if (chType !== 15 && chType !== 16) continue;
        const cid = String(ch?.id || "");
        if (!cid) continue;
        const parentId = ch.parent_id ? String(ch.parent_id) : null;
        const catName = parentId ? (catMap.get(parentId) || "") : "";
        const pos = Number(ch.position || 0);
        const isWl = wlSet.size ? (wlSet.has(cid) ? 1 : 0) : 0;
        const tags = (Array.isArray(ch.available_tags) ? ch.available_tags : [])
          .filter((t) => t?.id && t?.name)
          .map((t) => ({ tag_id: String(t.id), channel_id: cid, name: String(t.name) }));
        await env.DB.prepare(
          `INSERT INTO channels (
            channel_id, guild_id, guild_name, name, kind, parent_id, category_name, position, is_whitelisted, available_tags_json
          ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
          ON CONFLICT(channel_id) DO UPDATE SET
            guild_id = CASE WHEN excluded.guild_id != '' THEN excluded.guild_id ELSE channels.guild_id END,
            guild_name = CASE WHEN excluded.guild_name != '' THEN excluded.guild_name ELSE channels.guild_name END,
            name = CASE WHEN excluded.name != '' THEN excluded.name ELSE channels.name END,
            kind = excluded.kind,
            parent_id = COALESCE(excluded.parent_id, channels.parent_id),
            category_name = CASE WHEN excluded.category_name != '' THEN excluded.category_name ELSE channels.category_name END,
            position = excluded.position,
            is_whitelisted = excluded.is_whitelisted,
            available_tags_json = CASE WHEN excluded.available_tags_json != '[]' THEN excluded.available_tags_json ELSE channels.available_tags_json END`,
        ).bind(
          cid,
          gid,
          gName,
          String(ch.name || ""),
          chType === 16 ? "media" : "forum",
          parentId,
          catName,
          pos,
          isWl,
          JSON.stringify(tags),
        ).run();
        syncedChannels.push({ channel_id: cid, guild_id: gid, guild_name: gName, category_name: catName, name: String(ch.name || ""), is_whitelisted: Boolean(isWl) });
      }
    } catch (err) {
      errors.push({ scope: "guild_sync", id: gid, error: String(err?.message || err) });
    }
  }
  await recordMirrorEvent(env.DB, {
    scope: "sync",
    entity_type: "guild",
    target_id: asStrList(guildIds).join(","),
    type_code: "GUILD_CHANNELS_SYNCED",
    status: errors.length ? "partial" : "ok",
    counts: { guilds: syncedGuilds.length, channels: syncedChannels.length, errors: errors.length },
    message: `Synced ${syncedGuilds.length} guilds and ${syncedChannels.length} forum channels`,
  });
  return { guilds: syncedGuilds, channels: syncedChannels, errors };
}

export async function enqueueTargetedTask(db, { threadId, channelId, guildId, lastMessageId = "", nowStr = "" }) {
  const tid = String(threadId || "").trim();
  if (!tid) return false;
  const ts = nowStr || nowIso();
  const dedupeKey = `targeted_op_pin:${tid}`;
  const taskId = `task-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
  const res = await db.prepare(
    `INSERT OR IGNORE INTO crawl_tasks (
      task_id, dedupe_key, task_kind, thread_id, channel_id, guild_id,
      priority, status, attempts, run_after_ms, lease_owner, lease_until_ms,
      last_error, payload_json, created_at, updated_at
    ) VALUES (?, ?, 'targeted_op_pin', ?, ?, ?, 5, 'pending', 0, 0, NULL, 0, '', ?, ?, ?)`,
  ).bind(
    taskId,
    dedupeKey,
    tid,
    String(channelId || ""),
    String(guildId || ""),
    JSON.stringify({ last_message_id_remote: String(lastMessageId || "") }),
    ts,
    ts,
  ).run().catch(() => null);
  return Boolean(res?.meta?.changes);
}

export async function handleMirrorCoverageCheck(env, body = {}) {
  await ensureMirrorSchema(env.DB);
  const items = Array.isArray(body?.threads) ? body.threads.slice(0, 500) : [];
  const results = [];
  for (const item of items) {
    const tid = String(item?.thread_id || "").trim();
    if (!tid) continue;
    const remoteLast = String(item?.last_message_id || "").trim();
    const row = await env.DB.prepare("SELECT * FROM thread_crawl_index WHERE thread_id = ?").bind(tid).first().catch(() => null);
    if (!row) {
      results.push({ thread_id: tid, action: "fetch", coverage_level: "none", access_state: "ok", last_seen_msg_id: "" });
      continue;
    }
    const acc = String(row.access_state || "ok");
    if (acc === "forbidden_403" || acc === "deleted_404") {
      results.push({
        thread_id: tid,
        action: "skip_protected",
        coverage_level: String(row.coverage_level || "none"),
        access_state: acc,
        last_seen_msg_id: String(row.last_seen_msg_id || ""),
      });
      continue;
    }
    const cov = String(row.coverage_level || "none");
    const lastSeen = String(row.last_seen_msg_id || "");
    if (coverageRank(cov) >= coverageRank("op_pin_full") && (!remoteLast || compareSnowflakes(remoteLast, lastSeen) <= 0)) {
      results.push({ thread_id: tid, action: "skip_local", coverage_level: cov, access_state: acc, last_seen_msg_id: lastSeen });
      continue;
    }
    results.push({
      thread_id: tid,
      action: lastSeen ? "delta" : "fetch",
      coverage_level: cov,
      access_state: acc,
      last_seen_msg_id: lastSeen,
    });
  }
  return { results };
}

export async function handleMirrorPull(env, body = {}) {
  await ensureMirrorSchema(env.DB);
  const since = String(body?.since_updated_at || "").trim();
  const sinceTid = String(body?.since_thread_id || "").trim();
  const limit = Math.max(1, Math.min(500, Number(body?.limit || 200)));
  const includeTasks = body?.include_tasks !== false;

  const [guildsRes, channelsRes, recordTypesRes, threadsRes, crawlIdxRes] = await Promise.all([
    env.DB.prepare("SELECT * FROM guilds ORDER BY name ASC").all().catch(() => ({ results: [] })),
    env.DB.prepare("SELECT * FROM channels ORDER BY guild_id ASC, position ASC, name ASC").all().catch(() => ({ results: [] })),
    env.DB.prepare("SELECT * FROM record_types ORDER BY code ASC").all().catch(() => ({ results: [] })),
    since
      ? (sinceTid
          ? env.DB.prepare("SELECT * FROM threads WHERE (updated_at > ? OR (updated_at = ? AND thread_id > ?)) ORDER BY updated_at ASC, thread_id ASC LIMIT ?").bind(since, since, sinceTid, limit).all().catch(() => ({ results: [] }))
          : env.DB.prepare("SELECT * FROM threads WHERE updated_at > ? ORDER BY updated_at ASC, thread_id ASC LIMIT ?").bind(since, limit).all().catch(() => ({ results: [] })))
      : env.DB.prepare("SELECT * FROM threads ORDER BY updated_at ASC, thread_id ASC LIMIT ?").bind(limit).all().catch(() => ({ results: [] })),
    since
      ? env.DB.prepare("SELECT * FROM thread_crawl_index WHERE updated_at > ? ORDER BY updated_at ASC LIMIT ?").bind(since, limit).all().catch(() => ({ results: [] }))
      : env.DB.prepare("SELECT * FROM thread_crawl_index ORDER BY updated_at ASC LIMIT ?").bind(limit).all().catch(() => ({ results: [] })),
  ]);

  const threads = threadsRes.results || [];
  const tids = threads.map((t) => String(t.thread_id));
  const aids = [...new Set(threads.map((t) => String(t.author_id || "")).filter(Boolean))];
  const authors = [];
  const threadTags = [];
  const threadPins = [];
  for (let i = 0; i < aids.length; i += 80) {
    const chunk = aids.slice(i, i + 80);
    const ph = chunk.map(() => "?").join(",");
    const r = await env.DB.prepare(`SELECT * FROM authors WHERE author_id IN (${ph})`).bind(...chunk).all().catch(() => ({ results: [] }));
    authors.push(...(r.results || []));
  }
  for (let i = 0; i < tids.length; i += 80) {
    const chunk = tids.slice(i, i + 80);
    const ph = chunk.map(() => "?").join(",");
    const [tr, pr] = await Promise.all([
      env.DB.prepare(`SELECT * FROM thread_tags WHERE thread_id IN (${ph})`).bind(...chunk).all().catch(() => ({ results: [] })),
      env.DB.prepare(`SELECT * FROM thread_pins WHERE thread_id IN (${ph})`).bind(...chunk).all().catch(() => ({ results: [] })),
    ]);
    threadTags.push(...(tr.results || []));
    threadPins.push(...(pr.results || []));
  }

  let tasks = [];
  if (includeTasks) {
    const tRes = await env.DB.prepare(
      "SELECT * FROM crawl_tasks WHERE status = 'pending' ORDER BY priority ASC, created_at ASC LIMIT 100",
    ).all().catch(() => ({ results: [] }));
    tasks = tRes.results || [];
  }

  const nextCursor = threads.length ? String(threads[threads.length - 1].updated_at || since) : since;
  return {
    guilds: guildsRes.results || [],
    channels: channelsRes.results || [],
    authors,
    threads,
    thread_tags: threadTags,
    thread_pins: threadPins,
    thread_crawl_index: (crawlIdxRes.results || []).map((r) => ({
      ...r,
      protection_flags: safeJsonParse(r.protection_flags_json, []),
    })),
    record_types: recordTypesRes.results || [],
    crawl_tasks: tasks,
    next_cursor: nextCursor,
    has_more: threads.length >= limit,
  };
}

export async function handleMirrorPush(env, body = {}, maxEventsRows = 5000) {
  await ensureMirrorSchema(env.DB);
  const nowStr = nowIso();
  const counts = { guilds: 0, channels: 0, authors: 0, threads: 0, crawl_index: 0, record_types: 0, events: 0, pins: 0 };

  for (const g of Array.isArray(body?.guilds) ? body.guilds : []) {
    if (!g?.guild_id) continue;
    await env.DB.prepare(
      `INSERT INTO guilds (guild_id, name, icon_url, updated_at) VALUES (?, ?, ?, ?)
       ON CONFLICT(guild_id) DO UPDATE SET
         name = CASE WHEN excluded.name != '' THEN excluded.name ELSE guilds.name END,
         icon_url = COALESCE(excluded.icon_url, guilds.icon_url),
         updated_at = excluded.updated_at`,
    ).bind(String(g.guild_id), String(g.name || ""), g.icon_url || null, String(g.updated_at || nowStr)).run();
    counts.guilds += 1;
  }

  for (const ch of Array.isArray(body?.channels) ? body.channels : []) {
    if (!ch?.channel_id) continue;
    const tagsJson = typeof ch.available_tags_json === "string"
      ? ch.available_tags_json
      : JSON.stringify(ch.available_tags || []);
    await env.DB.prepare(
      `INSERT INTO channels (
        channel_id, guild_id, guild_name, name, kind, parent_id, category_name, position, is_whitelisted, available_tags_json
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
      ON CONFLICT(channel_id) DO UPDATE SET
        guild_id = CASE WHEN excluded.guild_id != '' THEN excluded.guild_id ELSE channels.guild_id END,
        guild_name = CASE WHEN excluded.guild_name != '' THEN excluded.guild_name ELSE channels.guild_name END,
        name = CASE WHEN excluded.name != '' THEN excluded.name ELSE channels.name END,
        parent_id = COALESCE(excluded.parent_id, channels.parent_id),
        category_name = CASE WHEN excluded.category_name != '' THEN excluded.category_name ELSE channels.category_name END,
        position = CASE WHEN excluded.position != 0 THEN excluded.position ELSE channels.position END,
        available_tags_json = CASE WHEN excluded.available_tags_json != '[]' THEN excluded.available_tags_json ELSE channels.available_tags_json END`,
    ).bind(
      String(ch.channel_id),
      String(ch.guild_id || ""),
      String(ch.guild_name || ""),
      String(ch.name || ""),
      String(ch.kind || "forum"),
      ch.parent_id || null,
      String(ch.category_name || ""),
      Number(ch.position || 0),
      ch.is_whitelisted ? 1 : 0,
      tagsJson,
    ).run();
    counts.channels += 1;
  }

  for (const a of Array.isArray(body?.authors) ? body.authors : []) {
    if (!a?.author_id) continue;
    await env.DB.prepare(
      `INSERT INTO authors (author_id, name, global_name, display_name, avatar_url, is_negative_cached, fetched_at)
       VALUES (?, ?, ?, ?, ?, ?, ?)
       ON CONFLICT(author_id) DO UPDATE SET
         name = CASE WHEN excluded.name != '' THEN excluded.name ELSE authors.name END,
         global_name = COALESCE(excluded.global_name, authors.global_name),
         display_name = CASE WHEN excluded.display_name != '' THEN excluded.display_name ELSE authors.display_name END,
         avatar_url = COALESCE(excluded.avatar_url, authors.avatar_url),
         fetched_at = excluded.fetched_at`,
    ).bind(
      String(a.author_id),
      String(a.name || ""),
      a.global_name || null,
      String(a.display_name || ""),
      a.avatar_url || null,
      a.is_negative_cached ? 1 : 0,
      String(a.fetched_at || nowStr),
    ).run();
    counts.authors += 1;
  }

  for (const t of Array.isArray(body?.threads) ? body.threads : []) {
    if (!t?.thread_id) continue;
    const title = String(t.title || "");
    const excerpt = String(t.first_message_excerpt || "").slice(0, 1200);
    const titleToks = String(t.title_tokens || tokenizeQuery(title).join(" "));
    const excerptToks = String(t.excerpt_tokens || (excerpt ? tokenizeQuery(excerpt).join(" ") : ""));
    const thumbsJson = typeof t.thumbnail_urls_json === "string"
      ? t.thumbnail_urls_json
      : JSON.stringify(t.thumbnail_urls || []);
    await env.DB.prepare(
      `INSERT INTO threads (
        thread_id, guild_id, channel_id, author_id, title,
        first_message_content, first_message_excerpt, created_at, last_active_at, archived_at,
        is_archived, reaction_count, reply_count, thumbnail_urls_json,
        title_tokens, excerpt_tokens, primary_source, updated_at, is_deleted
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'mirror_push', ?, ?)
      ON CONFLICT(thread_id) DO UPDATE SET
        guild_id = CASE WHEN excluded.guild_id != '' THEN excluded.guild_id ELSE threads.guild_id END,
        channel_id = CASE WHEN excluded.channel_id != '' THEN excluded.channel_id ELSE threads.channel_id END,
        author_id = CASE WHEN excluded.author_id != '' THEN excluded.author_id ELSE threads.author_id END,
        title = CASE WHEN excluded.title != '' THEN excluded.title ELSE threads.title END,
        first_message_content = CASE WHEN excluded.first_message_content != '' THEN excluded.first_message_content ELSE threads.first_message_content END,
        first_message_excerpt = CASE WHEN excluded.first_message_excerpt != '' THEN excluded.first_message_excerpt ELSE threads.first_message_excerpt END,
        last_active_at = CASE WHEN excluded.last_active_at IS NOT NULL AND (threads.last_active_at IS NULL OR excluded.last_active_at > threads.last_active_at) THEN excluded.last_active_at ELSE threads.last_active_at END,
        reaction_count = MAX(threads.reaction_count, excluded.reaction_count),
        reply_count = MAX(threads.reply_count, excluded.reply_count),
        title_tokens = CASE WHEN excluded.title_tokens != '' THEN excluded.title_tokens ELSE threads.title_tokens END,
        excerpt_tokens = CASE WHEN excluded.excerpt_tokens != '' THEN excluded.excerpt_tokens ELSE threads.excerpt_tokens END,
        updated_at = excluded.updated_at`,
    ).bind(
      String(t.thread_id),
      String(t.guild_id || ""),
      String(t.channel_id || ""),
      String(t.author_id || ""),
      title,
      String(t.first_message_content || "").slice(0, 4000),
      excerpt,
      t.created_at || null,
      t.last_active_at || null,
      t.archived_at || null,
      t.is_archived ? 1 : 0,
      Number(t.reaction_count || 0),
      Number(t.reply_count || 0),
      thumbsJson,
      titleToks,
      excerptToks,
      String(t.updated_at || nowStr),
      t.is_deleted ? 1 : 0,
    ).run();
    counts.threads += 1;
  }

  for (const rt of Array.isArray(body?.record_types) ? body.record_types : []) {
    if (!rt?.code) continue;
    const res = await ensureRecordType(env.DB, rt.code, rt);
    if (res.added) counts.record_types += 1;
  }

  for (const idx of Array.isArray(body?.thread_crawl_index) ? body.thread_crawl_index : []) {
    if (!idx?.thread_id) continue;
    const ex = await env.DB.prepare("SELECT * FROM thread_crawl_index WHERE thread_id = ?").bind(String(idx.thread_id)).first().catch(() => null);
    const merged = mergeCrawlIndexRow(ex, idx);
    await env.DB.prepare(
      `INSERT INTO thread_crawl_index (
        thread_id, guild_id, channel_id, coverage_level,
        last_seen_msg_id, last_message_id_remote,
        op_count, pin_count, bot_count, linked_count, other_skipped,
        access_state, protection_flags_json, last_event_code, source_node, updated_at
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
      ON CONFLICT(thread_id) DO UPDATE SET
        guild_id = excluded.guild_id,
        channel_id = excluded.channel_id,
        coverage_level = excluded.coverage_level,
        last_seen_msg_id = excluded.last_seen_msg_id,
        last_message_id_remote = excluded.last_message_id_remote,
        op_count = excluded.op_count,
        pin_count = excluded.pin_count,
        bot_count = excluded.bot_count,
        linked_count = excluded.linked_count,
        other_skipped = excluded.other_skipped,
        access_state = excluded.access_state,
        protection_flags_json = excluded.protection_flags_json,
        last_event_code = excluded.last_event_code,
        source_node = excluded.source_node,
        updated_at = excluded.updated_at`,
    ).bind(
      merged.thread_id,
      merged.guild_id,
      merged.channel_id,
      merged.coverage_level,
      merged.last_seen_msg_id,
      merged.last_message_id_remote,
      merged.op_count,
      merged.pin_count,
      merged.bot_count,
      merged.linked_count,
      merged.other_skipped,
      merged.access_state,
      JSON.stringify(merged.protection_flags),
      merged.last_event_code,
      merged.source_node,
      merged.updated_at,
    ).run();
    counts.crawl_index += 1;
  }

  for (const pin of Array.isArray(body?.thread_pins) ? body.thread_pins : []) {
    if (!pin?.thread_id || !pin?.message_id) continue;
    await env.DB.prepare(
      `INSERT OR REPLACE INTO thread_pins (thread_id, message_id, ts_ms, author_name, content, fetched_ms)
       VALUES (?, ?, ?, ?, ?, ?)`,
    ).bind(
      String(pin.thread_id),
      String(pin.message_id),
      Number(pin.ts_ms || 0),
      String(pin.author_name || ""),
      String(pin.content || "").slice(0, 2000),
      Number(pin.fetched_ms || Date.now()),
    ).run().catch(() => {});
    counts.pins += 1;
  }

  for (const evt of Array.isArray(body?.crawl_events_summary) ? body.crawl_events_summary.slice(0, 500) : []) {
    if (!evt?.type_code) continue;
    await recordMirrorEvent(env.DB, evt, maxEventsRows);
    counts.events += 1;
  }

  return { ok: true, counts, synced_at: nowStr };
}

export async function handleTasksClaim(env, body = {}) {
  await ensureMirrorSchema(env.DB);
  const workerId = String(body?.worker_id || "worker-anon").trim();
  const limit = Math.max(1, Math.min(50, Number(body?.limit || 10)));
  const leaseSeconds = Math.max(30, Math.min(3600, Number(body?.lease_seconds || 600)));
  const nowMs = Date.now();
  const leaseUntil = nowMs + leaseSeconds * 1000;
  const nowStr = nowIso();

  // Reclaim expired leases
  await env.DB.prepare(
    "UPDATE crawl_tasks SET status = 'pending', lease_owner = NULL, lease_until_ms = 0, updated_at = ? WHERE status = 'leased' AND lease_until_ms < ?",
  ).bind(nowStr, nowMs).run().catch(() => {});

  const rows = await env.DB.prepare(
    "SELECT * FROM crawl_tasks WHERE status = 'pending' AND run_after_ms <= ? ORDER BY priority ASC, created_at ASC LIMIT ?",
  ).bind(nowMs, limit).all().catch(() => ({ results: [] }));

  const claimed = [];
  for (const r of rows.results || []) {
    const upd = await env.DB.prepare(
      `UPDATE crawl_tasks SET status = 'leased', lease_owner = ?, lease_until_ms = ?, attempts = attempts + 1, updated_at = ?
       WHERE task_id = ? AND status = 'pending'`,
    ).bind(workerId, leaseUntil, nowStr, r.task_id).run().catch(() => null);
    if (upd?.meta?.changes) {
      claimed.push({
        ...r,
        status: "leased",
        lease_owner: workerId,
        lease_until_ms: leaseUntil,
        payload: safeJsonParse(r.payload_json, {}),
      });
    }
  }
  return { worker_id: workerId, tasks: claimed };
}

export async function handleTasksAck(env, body = {}) {
  await ensureMirrorSchema(env.DB);
  const taskId = String(body?.task_id || "").trim();
  if (!taskId) return { ok: false, detail: "task_id required" };
  const status = ["done", "pending", "blocked", "dead"].includes(body?.status) ? body.status : "done";
  const lastError = String(body?.last_error || "");
  const runAfterMs = Number(body?.run_after_ms || 0);
  const nowStr = nowIso();
  await env.DB.prepare(
    `UPDATE crawl_tasks SET status = ?, last_error = ?, run_after_ms = ?, lease_owner = NULL, lease_until_ms = 0, updated_at = ?
     WHERE task_id = ?`,
  ).bind(status, lastError, runAfterMs, nowStr, taskId).run();
  return { ok: true, task_id: taskId, status };
}
