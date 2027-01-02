/**
 * Runtime-tunable sync_config store + irregular jittered Discord REST sync engine.
 * Zero hardcoded guild/channel IDs, full Retry-After 429 backoff, round-robin rotation.
 */

import { classifySyncOutcome, pingHeartbeat, sendAlertWebhook } from "./alerts.js";
import { compareSnowflakes, coverageRank, enqueueTargetedTask, ensureMirrorSchema, syncGuildChannelsFromDiscord } from "./mirror.js";
import { DEFAULT_EXEMPTION_MARKERS, asStrList, safeJsonParse, tokenizeQuery } from "./helpers.js";

export const DEFAULT_SYNC_SETTINGS = {
  api_base: "https://discord.com/api/v10",
  user_agent: "OdysseiaIndexer/2.0",
  site_title: "",
  reconcile_cooldown_hours: 12,
  fetch_starter_message: false,
  max_429_cooldown_minutes: 60,
  request_timeout_ms: 15000,
  default_sort_method: "comprehensive",
  default_page_size: 24,
  ucb_strength_weight: 1.0,
  ucb_exploration_factor: 1.0,
  ucb_pool_size: 500,
  available_tags_limit: 100,
  refresh_cooldown_s: 180,
  refresh_batch_limit: 20,
  alert_enabled: true,
  alert_cooldown_minutes: 60,
  stale_alert_hours: 14,
  alert_on_429: false,
  default_exemption_markers: DEFAULT_EXEMPTION_MARKERS,
  channel_mappings: {},
};

const VALID_SORT_METHODS = new Set([
  "comprehensive",
  "created_at",
  "last_active",
  "reaction_count",
  "reply_count",
  "updated_at",
]);

function clampNum(value, fallback, min, max) {
  const num = Number(value);
  if (!Number.isFinite(num)) return fallback;
  return Math.min(max, Math.max(min, num));
}

function normalizeSettings(raw, env = {}) {
  const src = raw && typeof raw === "object" && !Array.isArray(raw) ? raw : {};
  const sortMethod = String(src.default_sort_method || env.DEFAULT_SORT_METHOD || DEFAULT_SYNC_SETTINGS.default_sort_method);
  const markers = asStrList(src.default_exemption_markers);
  const apiBase = String(src.api_base || env.DISCORD_API_BASE || DEFAULT_SYNC_SETTINGS.api_base)
    .trim()
    .replace(/\/+$/, "");
  const channelMappings = src.channel_mappings && typeof src.channel_mappings === "object" && !Array.isArray(src.channel_mappings)
    ? src.channel_mappings
    : safeJsonParse(env.CHANNEL_MAPPINGS_JSON, {});
  return {
    api_base: apiBase || DEFAULT_SYNC_SETTINGS.api_base,
    user_agent: String(src.user_agent || env.DISCORD_USER_AGENT || DEFAULT_SYNC_SETTINGS.user_agent).trim() || DEFAULT_SYNC_SETTINGS.user_agent,
    site_title: String(src.site_title || env.SITE_TITLE || DEFAULT_SYNC_SETTINGS.site_title).trim() || DEFAULT_SYNC_SETTINGS.site_title,
    reconcile_cooldown_hours: clampNum(src.reconcile_cooldown_hours ?? env.RECONCILE_COOLDOWN_HOURS, DEFAULT_SYNC_SETTINGS.reconcile_cooldown_hours, 0, 720),
    fetch_starter_message: src.fetch_starter_message !== undefined
      ? Boolean(src.fetch_starter_message)
      : String(env.FETCH_STARTER_MESSAGE || "").toLowerCase() === "true",
    max_429_cooldown_minutes: clampNum(src.max_429_cooldown_minutes ?? env.MAX_429_COOLDOWN_MINUTES, DEFAULT_SYNC_SETTINGS.max_429_cooldown_minutes, 1, 1440),
    request_timeout_ms: Math.round(clampNum(src.request_timeout_ms ?? env.DISCORD_REQUEST_TIMEOUT_MS, DEFAULT_SYNC_SETTINGS.request_timeout_ms, 1000, 30000)),
    default_sort_method: VALID_SORT_METHODS.has(sortMethod) ? sortMethod : DEFAULT_SYNC_SETTINGS.default_sort_method,
    default_page_size: Math.round(clampNum(src.default_page_size ?? env.DEFAULT_PAGE_SIZE, DEFAULT_SYNC_SETTINGS.default_page_size, 1, 100)),
    ucb_strength_weight: clampNum(src.ucb_strength_weight ?? env.UCB_STRENGTH_WEIGHT, DEFAULT_SYNC_SETTINGS.ucb_strength_weight, 0, 100),
    ucb_exploration_factor: clampNum(src.ucb_exploration_factor ?? env.UCB_EXPLORATION_FACTOR, DEFAULT_SYNC_SETTINGS.ucb_exploration_factor, 0, 100),
    ucb_pool_size: Math.round(clampNum(src.ucb_pool_size ?? env.SEARCH_UCB_POOL_SIZE, DEFAULT_SYNC_SETTINGS.ucb_pool_size, 50, 2000)),
    available_tags_limit: Math.round(clampNum(src.available_tags_limit ?? env.AVAILABLE_TAGS_LIMIT, DEFAULT_SYNC_SETTINGS.available_tags_limit, 10, 500)),
    refresh_cooldown_s: Math.round(clampNum(src.refresh_cooldown_s ?? env.MEDIA_REFRESH_COOLDOWN_S, DEFAULT_SYNC_SETTINGS.refresh_cooldown_s, 10, 3600)),
    refresh_batch_limit: Math.round(clampNum(src.refresh_batch_limit ?? env.MEDIA_REFRESH_BATCH_LIMIT, DEFAULT_SYNC_SETTINGS.refresh_batch_limit, 1, 50)),
    alert_enabled: src.alert_enabled !== undefined ? Boolean(src.alert_enabled) : DEFAULT_SYNC_SETTINGS.alert_enabled,
    alert_cooldown_minutes: Math.round(clampNum(src.alert_cooldown_minutes ?? env.ALERT_COOLDOWN_MINUTES, DEFAULT_SYNC_SETTINGS.alert_cooldown_minutes, 1, 1440)),
    stale_alert_hours: Math.round(clampNum(src.stale_alert_hours ?? env.STALE_ALERT_HOURS, DEFAULT_SYNC_SETTINGS.stale_alert_hours, 1, 168)),
    alert_on_429: src.alert_on_429 !== undefined ? Boolean(src.alert_on_429) : DEFAULT_SYNC_SETTINGS.alert_on_429,
    default_exemption_markers: markers.length ? markers : [...DEFAULT_EXEMPTION_MARKERS],
    channel_mappings: channelMappings && typeof channelMappings === "object" && !Array.isArray(channelMappings) ? channelMappings : {},
    channel_policies: src.channel_policies && typeof src.channel_policies === "object" && !Array.isArray(src.channel_policies) ? src.channel_policies : {},
  };
}

export function buildAuthHeader(token, authPrefix) {
  const cleanToken = String(token || "").trim();
  const cleanPrefix = String(authPrefix || "").trim();
  if (!cleanToken) return "";
  return cleanPrefix ? `${cleanPrefix} ${cleanToken}` : cleanToken;
}

export function normalizeSyncConfigRow(row, env = {}) {
  const envChannels = asStrList(env.DISCORD_FORUM_CHANNEL_IDS || "");
  const envGuilds = asStrList(env.DISCORD_GUILD_IDS || env.GUILD_ID || "");
  const cfgChannels = safeJsonParse(row?.channel_ids_json, []);
  const cfgGuilds = safeJsonParse(row?.guild_ids_json, []);
  const authPrefix = row && row.auth_prefix !== null && row.auth_prefix !== undefined
    ? String(row.auth_prefix).trim()
    : String(env.DISCORD_AUTH_PREFIX ?? "").trim();

  const minInterval = Math.round(clampNum(row?.min_interval_minutes ?? env.CRON_MIN_INTERVAL_MINUTES, 180, 1, 10080));
  const rawMax = Math.round(clampNum(row?.max_interval_minutes ?? env.CRON_MAX_INTERVAL_MINUTES, 420, 1, 10080));
  const maxInterval = Math.max(minInterval, rawMax);
  const settings = normalizeSettings(safeJsonParse(row?.settings_json, {}), env);

  return {
    enabled: row ? Boolean(row.enabled) : true,
    auth_prefix: authPrefix,
    guild_ids: Array.isArray(cfgGuilds) && cfgGuilds.length ? cfgGuilds.map(String).filter(Boolean) : envGuilds,
    channel_ids: Array.isArray(cfgChannels) && cfgChannels.length ? cfgChannels.map(String).filter(Boolean) : envChannels,
    min_interval_minutes: minInterval,
    max_interval_minutes: maxInterval,
    channels_per_run: Math.round(clampNum(row?.channels_per_run ?? env.CRON_CHANNELS_PER_RUN, 2, 1, 50)),
    threads_per_channel: Math.round(clampNum(row?.threads_per_channel ?? env.CRON_THREADS_PER_CHANNEL, 25, 1, 100)),
    include_active_threads: row ? Boolean(row.include_active_threads) : true,
    backfill_archived: row ? Boolean(row.backfill_archived) : true,
    sync_images: row ? Boolean(row.sync_images) : false,
    next_run_after_ms: Number(row?.next_run_after_ms || 0),
    last_run_at: row?.last_run_at || null,
    last_result: safeJsonParse(row?.last_result_json, {}),
    settings,
    token_configured: Boolean(String(env.DISCORD_TOKEN || env.DISCORD_BOT_TOKEN || "").trim()),
    alert_webhook_configured: Boolean(String(env.ALERT_WEBHOOK_URL || "").trim()),
    heartbeat_configured: Boolean(String(env.HEARTBEAT_URL || "").trim()),
  };
}

export function buildSyncPatch(cur, body = {}, env = {}) {
  const minInterval = body.min_interval_minutes !== undefined
    ? Math.round(clampNum(body.min_interval_minutes, cur.min_interval_minutes, 1, 10080))
    : cur.min_interval_minutes;
  const rawMax = body.max_interval_minutes !== undefined
    ? Math.round(clampNum(body.max_interval_minutes, cur.max_interval_minutes, 1, 10080))
    : cur.max_interval_minutes;
  const maxInterval = Math.max(minInterval, rawMax);

  const mergedSettings = body.settings && typeof body.settings === "object" && !Array.isArray(body.settings)
    ? normalizeSettings({ ...cur.settings, ...body.settings }, env)
    : normalizeSettings(cur.settings, env);

  return {
    enabled: body.enabled !== undefined ? (body.enabled ? 1 : 0) : (cur.enabled ? 1 : 0),
    auth_prefix: body.auth_prefix !== undefined ? String(body.auth_prefix).trim() : cur.auth_prefix,
    guild_ids_json: JSON.stringify(Array.isArray(body.guild_ids) ? body.guild_ids.map((s) => String(s).trim()).filter(Boolean) : cur.guild_ids),
    channel_ids_json: JSON.stringify(Array.isArray(body.channel_ids) ? body.channel_ids.map((s) => String(s).trim()).filter(Boolean) : cur.channel_ids),
    min_interval_minutes: minInterval,
    max_interval_minutes: maxInterval,
    channels_per_run: body.channels_per_run !== undefined ? Math.round(clampNum(body.channels_per_run, cur.channels_per_run, 1, 50)) : cur.channels_per_run,
    threads_per_channel: body.threads_per_channel !== undefined ? Math.round(clampNum(body.threads_per_channel, cur.threads_per_channel, 1, 100)) : cur.threads_per_channel,
    include_active_threads: body.include_active_threads !== undefined ? (body.include_active_threads ? 1 : 0) : (cur.include_active_threads ? 1 : 0),
    backfill_archived: body.backfill_archived !== undefined ? (body.backfill_archived ? 1 : 0) : (cur.backfill_archived ? 1 : 0),
    sync_images: body.sync_images !== undefined ? (body.sync_images ? 1 : 0) : (cur.sync_images ? 1 : 0),
    next_run_after_ms: body.reset_timer ? 0 : cur.next_run_after_ms,
    settings_json: JSON.stringify(mergedSettings),
    updated_at: new Date().toISOString(),
  };
}

export function snowflakeToIso(idStr) {
  const clean = String(idStr || "").trim();
  if (!/^\d{15,22}$/.test(clean)) return null;
  try {
    const ms = Number((BigInt(clean) >> 22n) + 1420070400000n);
    if (!Number.isFinite(ms) || ms < 1420070400000 || ms > Date.now() + 86400000) return null;
    return new Date(ms).toISOString();
  } catch {
    return null;
  }
}

export function buildDiscordAvatarUrl(authorObj) {
  const uid = String(authorObj?.id || "").trim();
  const hash = String(authorObj?.avatar || "").trim();
  if (!uid || !hash) return null;
  const ext = hash.startsWith("a_") ? "gif" : "png";
  return `https://cdn.discordapp.com/avatars/${uid}/${hash}.${ext}?size=128`;
}

export function computeSyncProgress(channelIds, dbChannels) {
  const byId = new Map((dbChannels || []).map((r) => [String(r.channel_id), r]));
  const ids = (channelIds && channelIds.length)
    ? [...new Set(channelIds.map(String).filter(Boolean))]
    : [...byId.keys()];
  let discovered = 0;
  let reconciled = 0;
  let backfilling = 0;
  for (const cid of ids) {
    const ch = byId.get(cid);
    if (!ch) continue;
    if (ch.last_discovered_at) discovered += 1;
    if (ch.archive_before_ts) backfilling += 1;
    else if (ch.last_reconciled_at) reconciled += 1;
  }
  return {
    total_channels: ids.length,
    discovered_channels: discovered,
    reconciled_channels: reconciled,
    backfilling_channels: backfilling,
    pending_channels: Math.max(0, ids.length - discovered),
  };
}

export async function loadSyncConfig(env) {
  await env.DB.prepare("INSERT OR IGNORE INTO sync_config (id) VALUES (1)").run().catch(() => {});
  const row = await env.DB.prepare("SELECT * FROM sync_config WHERE id = 1").first().catch(() => null);
  const cfg = normalizeSyncConfigRow(row, env);
  const chRes = await env.DB.prepare(
    "SELECT channel_id, archive_before_ts, last_discovered_at, last_reconciled_at FROM channels",
  ).all().catch(() => ({ results: [] }));
  cfg.progress = computeSyncProgress(cfg.channel_ids, chRes?.results || []);
  return cfg;
}

export async function saveSyncConfig(env, body) {
  const cur = await loadSyncConfig(env);
  const next = buildSyncPatch(cur, body, env);
  try {
    await env.DB.prepare(
      `UPDATE sync_config SET
        enabled=?, auth_prefix=?, guild_ids_json=?, channel_ids_json=?,
        min_interval_minutes=?, max_interval_minutes=?, channels_per_run=?,
        threads_per_channel=?, include_active_threads=?, backfill_archived=?,
        sync_images=?, next_run_after_ms=?, settings_json=?, updated_at=?
       WHERE id = 1`,
    ).bind(
      next.enabled, next.auth_prefix, next.guild_ids_json, next.channel_ids_json,
      next.min_interval_minutes, next.max_interval_minutes, next.channels_per_run,
      next.threads_per_channel, next.include_active_threads, next.backfill_archived,
      next.sync_images, next.next_run_after_ms, next.settings_json, next.updated_at,
    ).run();
  } catch {
    // Backward compatibility with legacy D1 schema prior to settings_json migration.
    await env.DB.prepare(
      `UPDATE sync_config SET
        enabled=?, auth_prefix=?, guild_ids_json=?, channel_ids_json=?,
        min_interval_minutes=?, max_interval_minutes=?, channels_per_run=?,
        threads_per_channel=?, include_active_threads=?, backfill_archived=?,
        sync_images=?, next_run_after_ms=?, updated_at=?
       WHERE id = 1`,
    ).bind(
      next.enabled, next.auth_prefix, next.guild_ids_json, next.channel_ids_json,
      next.min_interval_minutes, next.max_interval_minutes, next.channels_per_run,
      next.threads_per_channel, next.include_active_threads, next.backfill_archived,
      next.sync_images, next.next_run_after_ms, next.updated_at,
    ).run();
  }
  return loadSyncConfig(env);
}

/**
 * Select channels in fair round-robin order:
 * 1) Never-discovered channels first, then oldest last_discovered_at first.
 * 2) When not forced, skip channels fully reconciled within reconcileCooldownHours.
 */
export function selectRotatingChannels(channelIds, dbChannels, count, nowMs = Date.now(), reconcileCooldownHours = 12, force = false, channelPolicies = {}) {
  const byId = new Map((dbChannels || []).map((r) => [String(r.channel_id), r]));
  const policies = channelPolicies && typeof channelPolicies === "object" ? channelPolicies : {};
  const uniqueIds = [...new Set((channelIds || []).map(String).filter(Boolean))];

  const getPolicy = (cid) => (policies[cid] && typeof policies[cid] === "object" ? policies[cid] : {});

  const eligible = uniqueIds.filter((cid) => {
    if (force) return true;
    const pol = getPolicy(cid);
    const chCooldownH = pol.cooldown_hours !== undefined ? Number(pol.cooldown_hours) : Number(reconcileCooldownHours || 0);
    const chCooldownMs = Math.max(0, Number.isFinite(chCooldownH) ? chCooldownH : 0) * 3600 * 1000;
    const meta = byId.get(cid);
    if (!meta) return true;
    if (pol.cooldown_hours !== undefined && meta.last_discovered_at && chCooldownMs > 0) {
      const discMs = Date.parse(meta.last_discovered_at);
      if (Number.isFinite(discMs) && nowMs - discMs < chCooldownMs) return false;
    }
    if (chCooldownMs <= 0 || meta.archive_before_ts || !meta.last_reconciled_at) return true;
    const recMs = Date.parse(meta.last_reconciled_at);
    return !Number.isFinite(recMs) || nowMs - recMs >= chCooldownMs;
  });

  const pool = eligible.length ? eligible : uniqueIds;
  pool.sort((a, b) => {
    const pa = Number.isFinite(Number(getPolicy(a).priority)) ? Number(getPolicy(a).priority) : 1;
    const pb = Number.isFinite(Number(getPolicy(b).priority)) ? Number(getPolicy(b).priority) : 1;
    if (pa !== pb) return pa - pb;
    const da = byId.get(a)?.last_discovered_at || "";
    const db = byId.get(b)?.last_discovered_at || "";
    if (da !== db) return da < db ? -1 : 1;
    return a < b ? -1 : a > b ? 1 : 0;
  });
  return pool.slice(0, Math.max(1, Number(count || 1)));
}

function buildTagLookup(dbChannels) {
  const map = new Map();
  for (const ch of dbChannels || []) {
    const cid = String(ch.channel_id || "");
    const tags = safeJsonParse(ch.available_tags_json, []);
    const inner = new Map();
    if (Array.isArray(tags)) {
      for (const t of tags) {
        if (t && t.tag_id && t.name) inner.set(String(t.tag_id), String(t.name));
        else if (t && t.id && t.name) inner.set(String(t.id), String(t.name));
      }
    }
    map.set(cid, inner);
  }
  return map;
}

function extractStarterMediaUrls(msg) {
  const urls = [];
  const seen = new Set();
  const push = (u) => {
    if (u && typeof u === "string" && !seen.has(u)) {
      seen.add(u);
      urls.push(u);
    }
  };
  for (const att of msg?.attachments || []) {
    const ctype = String(att?.content_type || "").toLowerCase();
    const fname = String(att?.filename || "").toLowerCase();
    if (ctype.startsWith("image/") || /\.(jpg|jpeg|png|gif|webp)$/.test(fname)) {
      push(att.proxy_url || att.url);
    }
  }
  for (const emb of msg?.embeds || []) {
    if (emb?.image?.proxy_url || emb?.image?.url) push(emb.image.proxy_url || emb.image.url);
    if (emb?.thumbnail?.proxy_url || emb?.thumbnail?.url) push(emb.thumbnail.proxy_url || emb.thumbnail.url);
  }
  return urls;
}

async function fetchWithTimeout(fetchImpl, url, opts, timeoutMs) {
  if (typeof AbortController === "undefined" || !timeoutMs) {
    return fetchImpl(url, opts);
  }
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    return await fetchImpl(url, { ...opts, signal: ctrl.signal });
  } finally {
    clearTimeout(timer);
  }
}

async function parseRetryAfterMs(resp, fallbackMs) {
  const hdr = resp.headers?.get?.("Retry-After") || resp.headers?.get?.("retry-after");
  let sec = Number(hdr);
  if (!Number.isFinite(sec) || sec <= 0) {
    try {
      const body = await resp.json();
      sec = Number(body?.retry_after);
    } catch {
      sec = 0;
    }
  }
  return Number.isFinite(sec) && sec > 0 ? Math.ceil(sec * 1000) : fallbackMs;
}

async function upsertAuthorFromDiscord(env, authorObj, nowStr) {
  const aid = String(authorObj?.id || "").trim();
  if (!aid) return;
  const username = String(authorObj?.username || authorObj?.name || "").trim();
  const globalName = authorObj?.global_name ? String(authorObj.global_name).trim() : null;
  const displayName = globalName || username || "";
  const avatarUrl = buildDiscordAvatarUrl(authorObj);
  await env.DB.prepare(
    `INSERT INTO authors (author_id, name, global_name, display_name, avatar_url, is_negative_cached, fetched_at)
     VALUES (?, ?, ?, ?, ?, 0, ?)
     ON CONFLICT(author_id) DO UPDATE SET
       name = CASE WHEN excluded.name != '' THEN excluded.name ELSE authors.name END,
       global_name = COALESCE(excluded.global_name, authors.global_name),
       display_name = CASE WHEN excluded.display_name != '' THEN excluded.display_name ELSE authors.display_name END,
       avatar_url = COALESCE(excluded.avatar_url, authors.avatar_url),
       fetched_at = excluded.fetched_at`,
  ).bind(aid, username, globalName, displayName, avatarUrl, nowStr).run().catch(() => {});
}

function indexFirstMessages(data) {
  const map = new Map();
  for (const msg of data?.first_messages || []) {
    if (!msg || typeof msg !== "object") continue;
    const key = String(msg.channel_id || msg.id || "").trim();
    if (key) map.set(key, msg);
  }
  return map;
}

export async function upsertThreadFromDiscord(
  env,
  th,
  fallbackChannelId,
  fallbackGuildId,
  tagLookup,
  nowStr,
  options = {},
) {
  const tid = String(th?.id || "");
  if (!tid) return { ok: false, rateLimited: false, retryAfterMs: 0 };
  const cid = String(th.parent_id || fallbackChannelId || "");
  const gid = String(th.guild_id || fallbackGuildId || "");
  const title = String(th.name || "");
  const titleTokens = tokenizeQuery(title).join(" ");
  const createdAt = th.thread_metadata?.create_timestamp || snowflakeToIso(tid) || null;
  const archivedAt = th.thread_metadata?.archived ? (th.thread_metadata?.archive_timestamp || null) : null;
  const lastMsgIso = snowflakeToIso(th.last_message_id);
  const candidates = [lastMsgIso, th.thread_metadata?.archive_timestamp, createdAt]
    .filter(Boolean)
    .map((ts) => ({ ts: String(ts), ms: Date.parse(String(ts)) }))
    .filter((x) => Number.isFinite(x.ms));
  const lastActiveAt = candidates.length
    ? new Date(Math.max(...candidates.map((x) => x.ms))).toISOString()
    : null;
  const isArchived = th.thread_metadata?.archived ? 1 : 0;
  const replyCount = Math.max(
    Number(th.message_count ?? 0),
    Number(th.total_message_sent ?? 0),
  );

  let starterMsg = options.firstMessage || null;
  let rateLimited = false;
  let retryAfterMs = 0;

  if (!starterMsg && options.fetchStarterMessage && options.headers && options.fetchImpl) {
    try {
      const msgResp = await fetchWithTimeout(
        options.fetchImpl,
        `${options.apiBase}/channels/${encodeURIComponent(tid)}/messages/${encodeURIComponent(tid)}`,
        { headers: options.headers },
        options.timeoutMs,
      );
      if (msgResp.status === 429) {
        rateLimited = true;
        retryAfterMs = await parseRetryAfterMs(msgResp, 60000);
      } else if (msgResp.ok) {
        const rawMsg = await msgResp.json(); starterMsg = Array.isArray(rawMsg) ? (rawMsg.find((m) => String(m?.id || "") === tid) || null) : rawMsg;
      }
    } catch {
      // Non-fatal: retain metadata even if starter fetch fails.
    }
  }

  let fullContent = "";
  let excerpt = "";
  let reactionCount = 0;
  let thumbsJson = "[]";
  if (starterMsg) {
    fullContent = String(starterMsg.content || "").slice(0, 4000);
    excerpt = fullContent.slice(0, 1200);
    const reactions = Array.isArray(starterMsg.reactions) ? starterMsg.reactions : [];
    reactionCount = reactions.reduce((m, r) => Math.max(m, Number(r?.count || 0)), 0);
    if (options.syncImages) {
      thumbsJson = JSON.stringify(extractStarterMediaUrls(starterMsg));
    }
  }
  const excerptTokens = excerpt ? tokenizeQuery(excerpt).join(" ") : "";

  const authorObj = starterMsg?.author || th?.owner?.user || null;
  if (authorObj?.id) {
    await upsertAuthorFromDiscord(env, authorObj, nowStr);
  }
  const authorId = String(th.owner_id || authorObj?.id || "");

  await env.DB.prepare(
    `INSERT INTO threads (
      thread_id, guild_id, channel_id, author_id, title,
      first_message_content, first_message_excerpt, created_at, last_active_at, archived_at,
      is_archived, reaction_count, reply_count, thumbnail_urls_json,
      title_tokens, excerpt_tokens, primary_source, updated_at, is_deleted
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'cf_cron', ?, 0)
    ON CONFLICT(thread_id) DO UPDATE SET
      guild_id = CASE WHEN excluded.guild_id != '' THEN excluded.guild_id ELSE threads.guild_id END,
      channel_id = CASE WHEN excluded.channel_id != '' THEN excluded.channel_id ELSE threads.channel_id END,
      author_id = CASE WHEN threads.author_id = '' THEN excluded.author_id ELSE threads.author_id END,
      title = CASE WHEN excluded.title != '' THEN excluded.title ELSE threads.title END,
      first_message_content = CASE WHEN excluded.first_message_content != '' AND threads.first_message_content = '' THEN excluded.first_message_content ELSE threads.first_message_content END,
      first_message_excerpt = CASE WHEN excluded.first_message_excerpt != '' THEN excluded.first_message_excerpt ELSE threads.first_message_excerpt END,
      created_at = COALESCE(threads.created_at, excluded.created_at),
      last_active_at = CASE
        WHEN excluded.last_active_at IS NOT NULL AND (threads.last_active_at IS NULL OR excluded.last_active_at > threads.last_active_at)
        THEN excluded.last_active_at ELSE threads.last_active_at END,
      archived_at = COALESCE(excluded.archived_at, threads.archived_at),
      is_archived = excluded.is_archived,
      reaction_count = MAX(threads.reaction_count, excluded.reaction_count),
      reply_count = MAX(threads.reply_count, excluded.reply_count),
      thumbnail_urls_json = CASE
        WHEN excluded.thumbnail_urls_json != '[]' AND threads.thumbnail_urls_json = '[]'
        THEN excluded.thumbnail_urls_json ELSE threads.thumbnail_urls_json END,
      title_tokens = CASE WHEN excluded.title_tokens != '' THEN excluded.title_tokens ELSE threads.title_tokens END,
      excerpt_tokens = CASE WHEN excluded.excerpt_tokens != '' THEN excluded.excerpt_tokens ELSE threads.excerpt_tokens END,
      updated_at = excluded.updated_at`,
  ).bind(
    tid,
    gid,
    cid,
    authorId,
    title,
    fullContent,
    excerpt,
    createdAt,
    lastActiveAt,
    archivedAt,
    isArchived,
    reactionCount,
    replyCount,
    thumbsJson,
    titleTokens,
    excerptTokens,
    nowStr,
  ).run();

  const appliedTags = Array.isArray(th.applied_tags) ? th.applied_tags.map(String).filter(Boolean) : [];
  if (appliedTags.length) {
    const chTagMap = tagLookup?.get(cid);
    const stmts = [env.DB.prepare("DELETE FROM thread_tags WHERE thread_id = ?").bind(tid)];
    for (const tagId of appliedTags) {
      const tagName = chTagMap?.get(tagId) || tagId;
      stmts.push(
        env.DB.prepare("INSERT OR REPLACE INTO thread_tags (thread_id, tag_id, tag_name) VALUES (?, ?, ?)")
          .bind(tid, tagId, tagName),
      );
    }
    await env.DB.batch(stmts);
  }
  return { ok: true, rateLimited, retryAfterMs };
}

export async function runScheduledIndexSync(env, { force = false, syncGuildTree = false, fetchImpl = fetch } = {}) {
  const cfg = await loadSyncConfig(env);
  if (!cfg.enabled && !force) {
    return { skipped: true, reason: "sync_config.enabled is false" };
  }
  const nowMs = Date.now();
  if (!force && cfg.next_run_after_ms > nowMs) {
    return {
      skipped: true,
      reason: "jitter_wait",
      next_run_after_iso: new Date(cfg.next_run_after_ms).toISOString(),
    };
  }

  const token = String(env.DISCORD_TOKEN || env.DISCORD_BOT_TOKEN || "").trim();
  if (!token) {
    return { skipped: true, reason: "DISCORD_TOKEN secret not configured" };
  }

  const dbChannelsRes = await env.DB.prepare(
    "SELECT channel_id, guild_id, name, available_tags_json, archive_before_ts, last_discovered_at, last_reconciled_at FROM channels ORDER BY COALESCE(last_discovered_at, '') ASC, channel_id ASC",
  ).all();
  const dbChannels = dbChannelsRes.results || [];
  const channelMap = new Map(dbChannels.map((r) => [String(r.channel_id), r]));
  const tagLookup = buildTagLookup(dbChannels);

  const channelIds = cfg.channel_ids.length
    ? cfg.channel_ids
    : dbChannels.map((r) => String(r.channel_id)).filter(Boolean);
  const guildIds = cfg.guild_ids.length
    ? cfg.guild_ids
    : [...new Set(dbChannels.map((r) => String(r.guild_id || "")).filter(Boolean))];

  const authHeader = buildAuthHeader(token, cfg.auth_prefix);
  const headers = { Authorization: authHeader, "User-Agent": cfg.settings.user_agent };
  const apiBase = cfg.settings.api_base;
  const timeoutMs = cfg.settings.request_timeout_ms;
  const nowStr = new Date(nowMs).toISOString();
  const isUserToken = !cfg.auth_prefix;

  let activeSynced = 0;
  let archivedSynced = 0;
  let rateLimited = false;
  let retryAfterMs = 0;
  let needPerChannelActive = isUserToken;
  const checkedChannels = [];
  const errors = [];
  const channelFilterSet = new Set(channelIds);
  await ensureMirrorSchema(env.DB);
  const baseUpsertOpts = {
    fetchStarterMessage: cfg.settings.fetch_starter_message,
    syncImages: cfg.sync_images,
    isUserToken,
    headers,
    apiBase,
    timeoutMs,
    fetchImpl,
  };
  let localHits = 0;
  let tasksEnqueued = 0;
  const checkCoverageAndEnqueue = async (th, cid, gid) => {
    const tid = String(th?.id || "");
    if (!tid) return false;
    const remoteLast = String(th?.last_message_id || "");
    const cov = await env.DB.prepare("SELECT coverage_level, last_seen_msg_id, access_state FROM thread_crawl_index WHERE thread_id = ?").bind(tid).first().catch(() => null);
    if (cov) {
      if (cov.access_state === "forbidden_403" || cov.access_state === "deleted_404") {
        localHits += 1;
        return true;
      }
      if (coverageRank(cov.coverage_level) >= coverageRank("op_pin_full") && (!remoteLast || compareSnowflakes(remoteLast, cov.last_seen_msg_id) <= 0)) {
        localHits += 1;
        return true;
      }
    }
    const added = await enqueueTargetedTask(env.DB, { threadId: tid, channelId: cid, guildId: gid, lastMessageId: remoteLast, nowStr });
    if (added) tasksEnqueued += 1;
    return false;
  };
  if (syncGuildTree && guildIds.length) {
    await syncGuildChannelsFromDiscord(env, guildIds, channelIds, { fetchImpl, apiBase, headers }).catch(() => {});
  }

  // Select channels up front so both active (User Token fallback) and archived share fair rotation.
  const selected = channelIds.length
    ? selectRotatingChannels(
        channelIds,
        dbChannels,
        cfg.channels_per_run,
        nowMs,
        cfg.settings.reconcile_cooldown_hours,
        force,
        cfg.settings.channel_policies,
      )
    : [];

  // 1. Recent active threads:
  //    - Bot tokens use 1 call per guild (/guilds/{gid}/threads/active).
  //    - User tokens get 403 code 20002 on that endpoint, so they use per-channel /threads/search below.
  if (cfg.include_active_threads && !isUserToken && guildIds.length) {
    for (const gid of guildIds) {
      let resp;
      try {
        resp = await fetchWithTimeout(
          fetchImpl,
          `${apiBase}/guilds/${encodeURIComponent(gid)}/threads/active`,
          { headers },
          timeoutMs,
        );
      } catch (err) {
        errors.push({ scope: "active", id: gid, error: String(err?.message || err) });
        continue;
      }
      if (resp.status === 429) {
        rateLimited = true;
        retryAfterMs = Math.max(retryAfterMs, await parseRetryAfterMs(resp, 60000));
        errors.push({ scope: "active", id: gid, status: 429 });
        break;
      }
      if (resp.status === 403) {
        let code = 0;
        try {
          code = Number((await resp.clone().json())?.code || 0);
        } catch {
          code = 0;
        }
        if (code === 20002) {
          needPerChannelActive = true;
          break;
        }
        errors.push({ scope: "active", id: gid, status: 403 });
        continue;
      }
      if (!resp.ok) {
        errors.push({ scope: "active", id: gid, status: resp.status });
        continue;
      }
      const data = await resp.json();
      const threads = Array.isArray(data?.threads) ? data.threads : [];
      const firstMsgMap = indexFirstMessages(data);
      for (const th of threads) {
        const pid = String(th.parent_id || "");
        if (channelFilterSet.size && pid && !channelFilterSet.has(pid)) continue;
        const r = await upsertThreadFromDiscord(env, th, pid, gid, tagLookup, nowStr, {
          ...baseUpsertOpts,
          firstMessage: firstMsgMap.get(String(th.id)) || null,
        });
        if (r.ok) activeSynced += 1;
        if (r.rateLimited) {
          rateLimited = true;
          retryAfterMs = Math.max(retryAfterMs, r.retryAfterMs);
          errors.push({ scope: "starter", id: String(th.id), status: 429 });
          break;
        }
      }
      if (rateLimited) break;
    }
  }

  // 2. Fair round-robin per-channel metadata refresh, User-Token active search, and archived backfill
  if (!rateLimited && selected.length && (needPerChannelActive && cfg.include_active_threads || cfg.backfill_archived)) {
    for (const cid of selected) {
      checkedChannels.push(cid);
      const meta = channelMap.get(cid);
      const fallbackGuild = meta?.guild_id || (guildIds.length === 1 ? guildIds[0] : "");

      // One-time tag dictionary & channel name hydration when missing
      const existingTags = safeJsonParse(meta?.available_tags_json, []);
      if (!meta?.name || !Array.isArray(existingTags) || !existingTags.length) {
        try {
          const chResp = await fetchWithTimeout(
            fetchImpl,
            `${apiBase}/channels/${encodeURIComponent(cid)}`,
            { headers },
            timeoutMs,
          );
          if (chResp.status === 429) {
            rateLimited = true;
            retryAfterMs = Math.max(retryAfterMs, await parseRetryAfterMs(chResp, 60000));
            errors.push({ scope: "channel", id: cid, status: 429 });
            break;
          }
          if (chResp.ok) {
            const chData = await chResp.json();
            const tags = (Array.isArray(chData?.available_tags) ? chData.available_tags : [])
              .filter((t) => t?.id && t?.name)
              .map((t) => ({ tag_id: String(t.id), channel_id: cid, name: String(t.name) }));
            const chName = String(chData?.name || meta?.name || "");
            const chGuild = String(chData?.guild_id || fallbackGuild);
            const inner = new Map(tags.map((t) => [t.tag_id, t.name]));
            tagLookup.set(cid, inner);
            await env.DB.prepare(
              `INSERT INTO channels (channel_id, guild_id, name, kind, available_tags_json)
               VALUES (?, ?, ?, 'forum', ?)
               ON CONFLICT(channel_id) DO UPDATE SET
                 guild_id = CASE WHEN excluded.guild_id != '' THEN excluded.guild_id ELSE channels.guild_id END,
                 name = CASE WHEN excluded.name != '' THEN excluded.name ELSE channels.name END,
                 available_tags_json = CASE WHEN excluded.available_tags_json != '[]' THEN excluded.available_tags_json ELSE channels.available_tags_json END`,
            ).bind(cid, chGuild, chName, JSON.stringify(tags)).run().catch(() => {});
          }
        } catch {
          // Non-fatal: proceed with thread discovery even if tag refresh fails.
        }
      }

      // 2a. User-Token compatible active threads search (includes first_messages + authors + reactions!)
      if (cfg.include_active_threads && needPerChannelActive && !rateLimited) {
        try {
          const searchResp = await fetchWithTimeout(
            fetchImpl,
            `${apiBase}/channels/${encodeURIComponent(cid)}/threads/search?archived=false&sort_by=last_message_time&sort_order=desc&limit=${Math.max(1, Math.min(100, Number(cfg.settings.channel_policies?.[cid]?.threads_limit ?? cfg.threads_per_channel)))}`,
            { headers },
            timeoutMs,
          );
          if (searchResp.status === 429) {
            rateLimited = true;
            retryAfterMs = Math.max(retryAfterMs, await parseRetryAfterMs(searchResp, 60000));
            errors.push({ scope: "active_search", id: cid, status: 429 });
            break;
          }
          if (!searchResp.ok) {
            errors.push({ scope: "active_search", id: cid, status: searchResp.status });
          } else {
            const sData = await searchResp.json();
            const threads = Array.isArray(sData?.threads) ? sData.threads : [];
            const firstMsgMap = indexFirstMessages(sData);
            for (const th of threads) {
              const covered = await checkCoverageAndEnqueue(th, cid, fallbackGuild);
              const r = await upsertThreadFromDiscord(env, th, cid, fallbackGuild, tagLookup, nowStr, {
                ...baseUpsertOpts,
                fetchStarterMessage: covered ? false : baseUpsertOpts.fetchStarterMessage,
                firstMessage: firstMsgMap.get(String(th.id)) || null,
              });
              if (r.ok) activeSynced += 1;
              if (r.rateLimited) {
                rateLimited = true;
                retryAfterMs = Math.max(retryAfterMs, r.retryAfterMs);
                errors.push({ scope: "starter", id: String(th.id), status: 429 });
                break;
              }
            }
          }
        } catch (err) {
          errors.push({ scope: "active_search", id: cid, error: String(err?.message || err) });
        }
      }

      // 2b. Archived backfill (walks channels.archive_before_ts cursor; uses first_messages when present)
      if (cfg.backfill_archived && !rateLimited) {
        const before = meta?.archive_before_ts ? `&before=${encodeURIComponent(meta.archive_before_ts)}` : "";
        let resp;
        try {
          resp = await fetchWithTimeout(
            fetchImpl,
            `${apiBase}/channels/${encodeURIComponent(cid)}/threads/archived/public?limit=${Math.max(1, Math.min(100, Number(cfg.settings.channel_policies?.[cid]?.threads_limit ?? cfg.threads_per_channel)))}${before}`,
            { headers },
            timeoutMs,
          );
        } catch (err) {
          errors.push({ scope: "archived", id: cid, error: String(err?.message || err) });
          continue;
        }
        if (resp.status === 429) {
          rateLimited = true;
          retryAfterMs = Math.max(retryAfterMs, await parseRetryAfterMs(resp, 60000));
          errors.push({ scope: "archived", id: cid, status: 429 });
          break;
        }
        if (!resp.ok) {
          errors.push({ scope: "archived", id: cid, status: resp.status });
          continue;
        }
        const data = await resp.json();
        const threads = Array.isArray(data?.threads) ? data.threads : [];
        const firstMsgMap = indexFirstMessages(data);
        let oldestArchiveTs = meta?.archive_before_ts || null;
        for (const th of threads) {
          const r = await upsertThreadFromDiscord(env, th, cid, fallbackGuild, tagLookup, nowStr, {
            ...baseUpsertOpts,
            firstMessage: firstMsgMap.get(String(th.id)) || null,
          });
          if (r.ok) archivedSynced += 1;
          if (r.rateLimited) {
            rateLimited = true;
            retryAfterMs = Math.max(retryAfterMs, r.retryAfterMs);
            errors.push({ scope: "starter", id: String(th.id), status: 429 });
            break;
          }
          const ts = th.thread_metadata?.archive_timestamp || null;
          if (ts && (!oldestArchiveTs || ts < oldestArchiveTs)) oldestArchiveTs = ts;
        }
        const hasMore = Boolean(data?.has_more);
        if (!rateLimited) {
          await env.DB.prepare(
            `INSERT INTO channels (channel_id, guild_id, archive_before_ts, last_discovered_at, last_reconciled_at)
             VALUES (?, ?, ?, ?, CASE WHEN ? = 0 THEN ? ELSE NULL END)
             ON CONFLICT(channel_id) DO UPDATE SET
               archive_before_ts = excluded.archive_before_ts,
               last_discovered_at = excluded.last_discovered_at,
               last_reconciled_at = CASE WHEN ? = 0 THEN ? ELSE channels.last_reconciled_at END`,
          ).bind(
            cid, fallbackGuild, hasMore ? oldestArchiveTs : null, nowStr,
            hasMore ? 1 : 0, nowStr,
            hasMore ? 1 : 0, nowStr,
          ).run().catch(() => {});
        }
      } else if (!rateLimited) {
        await env.DB.prepare(
          `INSERT INTO channels (channel_id, guild_id, last_discovered_at)
           VALUES (?, ?, ?)
           ON CONFLICT(channel_id) DO UPDATE SET last_discovered_at = excluded.last_discovered_at`,
        ).bind(cid, fallbackGuild, nowStr).run().catch(() => {});
      }
    }
  }

  // Schedule next irregular jittered run (extended by Retry-After backoff on 429)
  const minM = cfg.min_interval_minutes;
  const maxM = Math.max(minM, cfg.max_interval_minutes);
  const jitterMin = minM + Math.floor(Math.random() * (maxM - minM + 1));
  const cappedRetryMs = Math.min(retryAfterMs, cfg.settings.max_429_cooldown_minutes * 60 * 1000);
  const delayMs = rateLimited
    ? Math.max(jitterMin * 60 * 1000, cappedRetryMs)
    : jitterMin * 60 * 1000;
  const nextMs = nowMs + delayMs;
  const prevAlertState = cfg.last_result?.alert_state || {};
  const result = {
    skipped: false,
    active_synced: activeSynced,
    archived_synced: archivedSynced,
    channels_checked: checkedChannels,
    rate_limited: rateLimited,
    retry_after_s: rateLimited ? Math.ceil(cappedRetryMs / 1000) : 0,
    errors,
    next_run_in_minutes: Math.round(delayMs / 60000),
    next_run_after_iso: new Date(nextMs).toISOString(),
  };

  const alertEval = classifySyncOutcome(result, cfg.settings, prevAlertState, nowMs);
  result.alert_state = alertEval.nextState;
  if (alertEval.shouldAlert && env.ALERT_WEBHOOK_URL) {
    result.alert_dispatch = await sendAlertWebhook(
      env,
      {
        severity: alertEval.severity,
        title: alertEval.title,
        message: alertEval.message,
        meta: {
          active_synced: activeSynced,
          archived_synced: archivedSynced,
          channels_checked: checkedChannels,
          errors_count: errors.length,
          consecutive_failures: alertEval.nextState.consecutive_failures,
        },
      },
      { fetchImpl },
    );
  }
  if (env.HEARTBEAT_URL) {
    result.heartbeat = await pingHeartbeat(env, { ok: !alertEval.isFailing, fetchImpl });
  }

  await env.DB.prepare(
    "UPDATE sync_config SET next_run_after_ms = ?, last_run_at = ?, last_result_json = ?, updated_at = ? WHERE id = 1",
  ).bind(nextMs, nowStr, JSON.stringify(result), nowStr).run().catch(() => {});

  return result;
}
