/**
 * Runtime-tunable sync_config store + irregular jittered Discord REST sync engine.
 * Zero hardcoded guild/channel IDs, full Retry-After 429 backoff, round-robin rotation.
 */

import { DEFAULT_EXEMPTION_MARKERS, asStrList, safeJsonParse, tokenizeQuery } from "./helpers.js";

export const DEFAULT_SYNC_SETTINGS = {
  api_base: "https://discord.com/api/v10",
  user_agent: "OdysseiaIndexer/2.0",
  site_title: "Odysseia 索引站",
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
    default_exemption_markers: markers.length ? markers : [...DEFAULT_EXEMPTION_MARKERS],
    channel_mappings: channelMappings && typeof channelMappings === "object" && !Array.isArray(channelMappings) ? channelMappings : {},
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

export async function loadSyncConfig(env) {
  await env.DB.prepare("INSERT OR IGNORE INTO sync_config (id) VALUES (1)").run().catch(() => {});
  const row = await env.DB.prepare("SELECT * FROM sync_config WHERE id = 1").first().catch(() => null);
  return normalizeSyncConfigRow(row, env);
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
export function selectRotatingChannels(channelIds, dbChannels, count, nowMs = Date.now(), reconcileCooldownHours = 12, force = false) {
  const byId = new Map((dbChannels || []).map((r) => [String(r.channel_id), r]));
  const cooldownMs = Math.max(0, Number(reconcileCooldownHours || 0)) * 3600 * 1000;
  const uniqueIds = [...new Set((channelIds || []).map(String).filter(Boolean))];

  const eligible = uniqueIds.filter((cid) => {
    if (force || cooldownMs <= 0) return true;
    const meta = byId.get(cid);
    if (!meta || meta.archive_before_ts || !meta.last_reconciled_at) return true;
    const recMs = Date.parse(meta.last_reconciled_at);
    return !Number.isFinite(recMs) || nowMs - recMs >= cooldownMs;
  });

  const pool = eligible.length ? eligible : uniqueIds;
  pool.sort((a, b) => {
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
  if (!tid) return false;
  const cid = String(th.parent_id || fallbackChannelId || "");
  const gid = String(th.guild_id || fallbackGuildId || "");
  const title = String(th.name || "");
  const titleTokens = tokenizeQuery(title).join(" ");
  const createdAt = th.thread_metadata?.create_timestamp || null;
  const archivedAt = th.thread_metadata?.archived ? (th.thread_metadata?.archive_timestamp || null) : null;
  const lastActiveAt = th.thread_metadata?.archive_timestamp || createdAt || null;
  const isArchived = th.thread_metadata?.archived ? 1 : 0;
  const replyCount = Number(th.message_count ?? th.total_message_sent ?? 0);

  let excerpt = "";
  let reactionCount = 0;
  let thumbsJson = "[]";
  if (options.fetchStarterMessage && options.headers && options.fetchImpl) {
    try {
      const msgResp = await fetchWithTimeout(
        options.fetchImpl,
        `${options.apiBase}/channels/${encodeURIComponent(tid)}/messages/${encodeURIComponent(tid)}`,
        { headers: options.headers },
        options.timeoutMs,
      );
      if (msgResp.ok) {
        const msg = await msgResp.json();
        excerpt = String(msg?.content || "").slice(0, 1200);
        const reactions = Array.isArray(msg?.reactions) ? msg.reactions : [];
        reactionCount = reactions.reduce((m, r) => Math.max(m, Number(r?.count || 0)), 0);
        if (options.syncImages) {
          thumbsJson = JSON.stringify(extractStarterMediaUrls(msg));
        }
      }
    } catch {
      // Non-fatal: retain metadata even if starter fetch fails.
    }
  }
  const excerptTokens = excerpt ? tokenizeQuery(excerpt).join(" ") : "";

  await env.DB.prepare(
    `INSERT INTO threads (
      thread_id, guild_id, channel_id, author_id, title,
      first_message_excerpt, created_at, last_active_at, archived_at,
      is_archived, reaction_count, reply_count, thumbnail_urls_json,
      title_tokens, excerpt_tokens, primary_source, updated_at, is_deleted
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'cf_cron', ?, 0)
    ON CONFLICT(thread_id) DO UPDATE SET
      guild_id = CASE WHEN excluded.guild_id != '' THEN excluded.guild_id ELSE threads.guild_id END,
      channel_id = CASE WHEN excluded.channel_id != '' THEN excluded.channel_id ELSE threads.channel_id END,
      author_id = CASE WHEN threads.author_id = '' THEN excluded.author_id ELSE threads.author_id END,
      title = CASE WHEN excluded.title != '' THEN excluded.title ELSE threads.title END,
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
    String(th.owner_id || ""),
    title,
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
  return true;
}

export async function runScheduledIndexSync(env, { force = false, fetchImpl = fetch } = {}) {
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
    "SELECT channel_id, guild_id, available_tags_json, archive_before_ts, last_discovered_at, last_reconciled_at FROM channels ORDER BY COALESCE(last_discovered_at, '') ASC, channel_id ASC",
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

  let activeSynced = 0;
  let archivedSynced = 0;
  let rateLimited = false;
  let retryAfterMs = 0;
  const checkedChannels = [];
  const errors = [];
  const channelFilterSet = new Set(channelIds);
  const upsertOpts = {
    fetchStarterMessage: cfg.settings.fetch_starter_message,
    syncImages: cfg.sync_images,
    headers,
    apiBase,
    timeoutMs,
    fetchImpl,
  };

  // 1. Recent active threads (1 API call per guild covers all active forum threads)
  if (cfg.include_active_threads && guildIds.length) {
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
      if (!resp.ok) {
        errors.push({ scope: "active", id: gid, status: resp.status });
        continue;
      }
      const data = await resp.json();
      const threads = Array.isArray(data?.threads) ? data.threads : [];
      for (const th of threads) {
        const pid = String(th.parent_id || "");
        if (channelFilterSet.size && pid && !channelFilterSet.has(pid)) continue;
        if (await upsertThreadFromDiscord(env, th, pid, gid, tagLookup, nowStr, upsertOpts)) {
          activeSynced += 1;
        }
      }
    }
  }

  // 2. Fair round-robin archived backfill (walks channels.archive_before_ts cursor)
  if (cfg.backfill_archived && !rateLimited && channelIds.length) {
    const selected = selectRotatingChannels(
      channelIds,
      dbChannels,
      cfg.channels_per_run,
      nowMs,
      cfg.settings.reconcile_cooldown_hours,
      force,
    );
    for (const cid of selected) {
      checkedChannels.push(cid);
      const meta = channelMap.get(cid);
      const before = meta?.archive_before_ts ? `&before=${encodeURIComponent(meta.archive_before_ts)}` : "";
      let resp;
      try {
        resp = await fetchWithTimeout(
          fetchImpl,
          `${apiBase}/channels/${encodeURIComponent(cid)}/threads/archived/public?limit=${cfg.threads_per_channel}${before}`,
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
      let oldestArchiveTs = meta?.archive_before_ts || null;
      const fallbackGuild = meta?.guild_id || (guildIds.length === 1 ? guildIds[0] : "");
      for (const th of threads) {
        if (await upsertThreadFromDiscord(env, th, cid, fallbackGuild, tagLookup, nowStr, upsertOpts)) {
          archivedSynced += 1;
        }
        const ts = th.thread_metadata?.archive_timestamp || null;
        if (ts && (!oldestArchiveTs || ts < oldestArchiveTs)) oldestArchiveTs = ts;
      }
      const hasMore = Boolean(data?.has_more);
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

  await env.DB.prepare(
    "UPDATE sync_config SET next_run_after_ms = ?, last_run_at = ?, last_result_json = ?, updated_at = ? WHERE id = 1",
  ).bind(nextMs, nowStr, JSON.stringify(result), nowStr).run().catch(() => {});

  return result;
}
