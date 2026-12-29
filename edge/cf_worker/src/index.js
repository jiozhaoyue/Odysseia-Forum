/**
 * Odysseia Indexer Edge Worker — implements contracts/api.openapi.json v2.0.0.
 * - Full RS256 JWKS verification for Cloudflare Access (fail-closed)
 * - Same-origin Static Assets hosting + /v1/* API (zero CORS exposure)
 * - Bounded D1 FTS5 + Intl.Segmenter('zh-CN') search with virtual tags & DSL parity
 * - Runtime-tunable sync_config & /v1/meta/config (zero hardcoding)
 * - Full personal/community + archive API with D1-safe chunking
 */

import {
  BACKUP_FORMAT,
  COMPATIBLE_FORMATS,
  b64urlToBytes,
  b64urlToJson,
  computeUcb1,
  corsHeaders,
  fetchTagsByThreadIds,
  formatThreadSummary,
  ftsQuote,
  getCookie,
  jsonResponse,
  mapBooklistRow,
  mapPrefsRow,
  normalizeBackup,
  normalizeTeamDomain,
  nowIso,
  parseDateFilter,
  parseIntRange,
  parseKeywordsDsl,
  queryAllInChunks,
  resolveVirtualTags,
  runInBatches,
  safeJsonParse,
  timingSafeEqual,
  tokenizeQuery,
  asStrList,
} from "./helpers.js";
import { sendAlertWebhook } from "./alerts.js";
import { ensureMirrorSchema, handleMirrorCoverageCheck, handleMirrorPull, handleMirrorPush, handleTasksAck, handleTasksClaim, syncGuildChannelsFromDiscord } from "./mirror.js";
import { loadSyncConfig, runScheduledIndexSync, saveSyncConfig } from "./sync.js";

function isAdmin(principal) {
  return Boolean(principal && Array.isArray(principal.roles) && principal.roles.includes("admin"));
}

function resolveAdminRoles({ subject = "", email = "", discordRoles = [] }, env) {
  const cleanSub = String(subject || "").trim();
  const cleanEmail = String(email || "").trim().toLowerCase();
  const adminEmails = new Set(asStrList(env.ADMIN_EMAILS || "").map((s) => s.toLowerCase()));
  const adminUsers = new Set(asStrList(env.ADMIN_USER_IDS || ""));
  const adminRoleIds = new Set(asStrList(env.ADMIN_ROLE_IDS || ""));
  const matched =
    (cleanEmail && adminEmails.has(cleanEmail)) ||
    (cleanSub && adminUsers.has(cleanSub)) ||
    (Array.isArray(discordRoles) && discordRoles.some((r) => adminRoleIds.has(String(r))));
  return matched ? ["admin"] : [];
}

const memoryRoleCache = new Map();
const refreshCooldown = new Map();
const jwksCache = new Map(); // url -> { keys: Map<kid, CryptoKey>, expiresAt: number }

async function getAccessJwkKey(teamDomain, kid) {
  const certsUrl = `${teamDomain}/cdn-cgi/access/certs`;
  const now = Date.now();
  let entry = jwksCache.get(certsUrl);
  if (!entry || entry.expiresAt <= now || (kid && !entry.keys.has(kid))) {
    const res = await fetch(certsUrl, { headers: { Accept: "application/json" } });
    if (!res.ok) return null;
    const data = await res.json();
    const keys = new Map();
    for (const jwk of data.keys || []) {
      if (jwk.kty !== "RSA" || !jwk.kid) continue;
      const cryptoKey = await crypto.subtle.importKey(
        "jwk",
        jwk,
        { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
        false,
        ["verify"],
      );
      keys.set(String(jwk.kid), cryptoKey);
    }
    entry = { keys, expiresAt: now + 10 * 60 * 1000 };
    jwksCache.set(certsUrl, entry);
  }
  return kid ? entry.keys.get(String(kid)) || null : null;
}

async function verifyCfAccessJwt(token, env) {
  const parts = token.split(".");
  if (parts.length !== 3) return null;
  const teamDomain = normalizeTeamDomain(env.CF_ACCESS_TEAM_DOMAIN);
  const expectedAud = String(env.CF_ACCESS_AUD || "").trim();
  if (!teamDomain || !expectedAud) return null;

  let header;
  let payload;
  try {
    header = b64urlToJson(parts[0]);
    payload = b64urlToJson(parts[1]);
  } catch {
    return null;
  }
  if (header.alg !== "RS256" || !header.kid) return null;

  const key = await getAccessJwkKey(teamDomain, header.kid);
  if (!key) return null;

  const enc = new TextEncoder();
  const valid = await crypto.subtle.verify(
    "RSASSA-PKCS1-v1_5",
    key,
    b64urlToBytes(parts[2]),
    enc.encode(`${parts[0]}.${parts[1]}`),
  );
  if (!valid) return null;

  const nowSec = Math.floor(Date.now() / 1000);
  if (!payload.exp || Number(payload.exp) <= nowSec) return null;
  if (payload.nbf && Number(payload.nbf) > nowSec + 30) return null;

  const aud = Array.isArray(payload.aud) ? payload.aud : [payload.aud];
  if (!aud.includes(expectedAud)) return null;

  const iss = String(payload.iss || "").replace(/\/+$/, "");
  if (iss && iss !== teamDomain) return null;

  const email = String(payload.email || "").trim().toLowerCase();
  const allowedEmails = asStrList(env.ALLOWED_EMAILS || "").map((s) => s.toLowerCase());
  if (allowedEmails.length > 0 && (!email || !allowedEmails.includes(email))) return null;

  const subject = String(payload.sub || email || "");
  if (!subject) return null;
  const roles = resolveAdminRoles({ subject, email }, env);
  return { subject, provider: "cf_access", display_name: email || subject, roles };
}

async function verifyHs256Jwt(token, secret) {
  const parts = token.split(".");
  if (parts.length !== 3 || !secret) return null;
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey(
    "raw",
    enc.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["verify"],
  );
  const valid = await crypto.subtle.verify(
    "HMAC",
    key,
    b64urlToBytes(parts[2]),
    enc.encode(`${parts[0]}.${parts[1]}`),
  );
  if (!valid) return null;
  const payload = b64urlToJson(parts[1]);
  if (!payload.exp || payload.exp <= Math.floor(Date.now() / 1000)) return null;
  return payload;
}

async function getDiscordAccessCached(env, userId) {
  const adminUsers = new Set(asStrList(env.ADMIN_USER_IDS || ""));
  const isUidAdmin = adminUsers.has(String(userId));
  const needRoleLookup = Boolean(env.BOT_TOKEN && env.GUILD_ID && (env.ROLE_IDS || env.ADMIN_ROLE_IDS));
  if (!needRoleLookup) {
    return { ok: true, isAdmin: isUidAdmin };
  }
  const ttlS = Number(env.DISCORD_ROLE_CACHE_TTL_S || 21600);
  const cacheKey = `role:v2:${env.GUILD_ID}:${userId}`;
  if (env.ROLE_CACHE) {
    const cached = await env.ROLE_CACHE.get(cacheKey);
    if (cached) {
      const parsed = safeJsonParse(cached, null);
      if (parsed && typeof parsed.ok === "boolean") {
        return { ok: parsed.ok, isAdmin: Boolean(parsed.isAdmin) || isUidAdmin };
      }
    }
  } else {
    const hit = memoryRoleCache.get(cacheKey);
    if (hit && hit.exp > Date.now()) {
      return { ok: hit.ok, isAdmin: hit.isAdmin || isUidAdmin };
    }
  }
  const res = await fetch(`https://discord.com/api/v10/guilds/${env.GUILD_ID}/members/${userId}`, {
    headers: { Authorization: `Bot ${env.BOT_TOKEN}` },
  });
  let ok = false;
  let roleAdmin = false;
  if (res.ok) {
    const member = await res.json();
    const memberRoles = Array.isArray(member.roles) ? member.roles.map(String) : [];
    const allowed = new Set(asStrList(env.ROLE_IDS || ""));
    const adminRoleIds = new Set(asStrList(env.ADMIN_ROLE_IDS || ""));
    roleAdmin = adminRoleIds.size > 0 && memberRoles.some((r) => adminRoleIds.has(r));
    ok = allowed.size === 0 ? true : (roleAdmin || memberRoles.some((r) => allowed.has(r)));
  }
  const effectiveTtl = ok ? ttlS : 300;
  const val = { ok, isAdmin: roleAdmin };
  if (env.ROLE_CACHE) {
    await env.ROLE_CACHE.put(cacheKey, JSON.stringify(val), { expirationTtl: effectiveTtl });
  } else {
    memoryRoleCache.set(cacheKey, { ...val, exp: Date.now() + effectiveTtl * 1000 });
  }
  return { ok, isAdmin: roleAdmin || isUidAdmin };
}

async function authenticate(request, env) {
  const syncServiceToken = String(env.SYNC_SERVICE_TOKEN || "").trim();
  if (syncServiceToken) {
    const authHdr = request.headers.get("Authorization") || "";
    const candidate = (authHdr.toLowerCase().startsWith("bearer ") ? authHdr.slice(7).trim() : "")
      || (request.headers.get("X-API-Key") || "").trim();
    if (candidate && timingSafeEqual(candidate, syncServiceToken)) {
      return { subject: "sync-worker", provider: "service_token", display_name: "Mirror Worker", roles: ["admin", "sync"] };
    }
  }
  const mode = env.AUTH_MODE || "cf_access";

  if (mode === "cf_access") {
    const assertion = request.headers.get("CF-Access-Jwt-Assertion") || getCookie(request, "CF_Authorization");
    if (!assertion) return null;
    return verifyCfAccessJwt(assertion, env);
  }

  if (mode === "api_token") {
    const expectedAdmin = String(env.ADMIN_API_TOKEN || "").trim();
    const expected = String(env.API_TOKEN || "").trim();
    if (!expected && !expectedAdmin) return null;
    const auth = request.headers.get("Authorization") || "";
    const candidate = (auth.toLowerCase().startsWith("bearer ") ? auth.slice(7).trim() : "")
      || (request.headers.get("X-API-Key") || "").trim()
      || getCookie(request, "ody_token").trim();
    if (!candidate) return null;
    if (expectedAdmin && timingSafeEqual(candidate, expectedAdmin)) {
      return { subject: "admin", provider: "api_token", display_name: "Admin", roles: ["admin"] };
    }
    if (expected && timingSafeEqual(candidate, expected)) {
      const apiTokenIsAdmin = !expectedAdmin && String(env.API_TOKEN_IS_ADMIN || "").toLowerCase() === "true";
      return {
        subject: apiTokenIsAdmin ? "admin" : "user",
        provider: "api_token",
        display_name: apiTokenIsAdmin ? "Admin" : "Member",
        roles: apiTokenIsAdmin ? ["admin"] : [],
      };
    }
    return null;
  }

  if (mode === "discord_oauth_cached") {
    const auth = request.headers.get("Authorization") || "";
    const token = (auth.toLowerCase().startsWith("bearer ") ? auth.slice(7).trim() : "")
      || getCookie(request, "session").trim();
    if (!token) return null;
    const payload = await verifyHs256Jwt(token, env.JWT_SECRET);
    if (!payload) return null;
    const uid = String(payload.id || payload.sub || "");
    if (!uid) return null;
    const access = await getDiscordAccessCached(env, uid);
    if (!access.ok) return null;
    return {
      subject: uid,
      provider: "discord_oauth_cached",
      display_name: String(payload.username || uid),
      roles: access.isAdmin ? ["admin"] : [],
    };
  }

  return null;
}

function applyDateClause(where, params, col, rawVal, isEnd) {
  const parsed = parseDateFilter(rawVal, isEnd);
  if (!parsed) return;
  if (parsed.dateOnly) {
    where.push(`substr(${col}, 1, 10) ${isEnd ? "<=" : ">="} ?`);
    params.push(parsed.dateOnly);
  } else if (parsed.iso) {
    where.push(`${col} ${isEnd ? "<=" : ">="} ?`);
    params.push(parsed.iso);
  }
}

async function handleSearch(request, env, runtimeCfg, principal = null) {
  const q = await request.json();
  const s = runtimeCfg.settings;
  const limit = Math.min(100, Math.max(1, Number(q.limit || s.default_page_size)));
  const offset = Math.max(0, Number(q.offset || 0));

  const resolved = resolveVirtualTags({
    channelIds: q.channel_ids,
    includeTags: q.include_tags,
    excludeTags: q.exclude_tags,
    channelMappings: s.channel_mappings,
  });

  if (Array.isArray(q.channel_ids) && q.channel_ids.length && !resolved.effectiveChannels.length) {
    return jsonResponse(
      { total: 0, limit, offset, results: [], available_tags: [], virtual_tags: resolved.virtualTags },
      200, request, env,
    );
  }

  const where = [];
  const params = [];

  if (!q.include_deleted) where.push("t.is_deleted = 0");
  if (q.guild_id && !resolved.effectiveChannels.length) {
    where.push("t.guild_id = ?");
    params.push(String(q.guild_id));
  }
  if (resolved.effectiveChannels.length) {
    where.push(`t.channel_id IN (${resolved.effectiveChannels.map(() => "?").join(",")})`);
    params.push(...resolved.effectiveChannels);
  }
  if (Array.isArray(q.exclude_thread_ids) && q.exclude_thread_ids.length) {
    const cappedEx = q.exclude_thread_ids.slice(0, 60).map(String);
    where.push(`t.thread_id NOT IN (${cappedEx.map(() => "?").join(",")})`);
    params.push(...cappedEx);
  }
  if (Array.isArray(q.include_authors) && q.include_authors.length) {
    where.push(`t.author_id IN (${q.include_authors.map(() => "?").join(",")})`);
    params.push(...q.include_authors.map(String));
  }
  if (Array.isArray(q.exclude_authors) && q.exclude_authors.length) {
    where.push(`t.author_id NOT IN (${q.exclude_authors.map(() => "?").join(",")})`);
    params.push(...q.exclude_authors.map(String));
  }
  if (q.has_card) where.push("t.has_card = 1");

  applyDateClause(where, params, "t.created_at", q.created_after, false);
  applyDateClause(where, params, "t.created_at", q.created_before, true);
  applyDateClause(where, params, "t.last_active_at", q.active_after, false);
  applyDateClause(where, params, "t.last_active_at", q.active_before, true);

  const [rMin, rMax] = parseIntRange(q.reaction_count_range);
  if (rMin !== null) { where.push("t.reaction_count >= ?"); params.push(rMin); }
  if (rMax !== null) { where.push("t.reaction_count <= ?"); params.push(rMax); }
  const [rpMin, rpMax] = parseIntRange(q.reply_count_range);
  if (rpMin !== null) { where.push("t.reply_count >= ?"); params.push(rpMin); }
  if (rpMax !== null) { where.push("t.reply_count <= ?"); params.push(rpMax); }

  if (resolved.realInc.length) {
    const ph = resolved.realInc.map(() => "?").join(",");
    if (q.tag_logic === "or") {
      where.push(`EXISTS (SELECT 1 FROM thread_tags tt WHERE tt.thread_id = t.thread_id AND tt.tag_name IN (${ph}))`);
      params.push(...resolved.realInc);
    } else {
      where.push(`(SELECT COUNT(DISTINCT tt.tag_name) FROM thread_tags tt WHERE tt.thread_id = t.thread_id AND tt.tag_name IN (${ph})) = ?`);
      params.push(...resolved.realInc, new Set(resolved.realInc).size);
    }
  }
  if (resolved.realExc.length) {
    const ph = resolved.realExc.map(() => "?").join(",");
    where.push(`NOT EXISTS (SELECT 1 FROM thread_tags tt WHERE tt.thread_id = t.thread_id AND tt.tag_name IN (${ph}))`);
    params.push(...resolved.realExc);
  }

  const dsl = parseKeywordsDsl(q.keywords);
  const effectiveAuthor = q.author_name || dsl.authorName;
  if (effectiveAuthor) {
    const like = `%${String(effectiveAuthor).toLowerCase()}%`;
    where.push("(LOWER(COALESCE(a.name,'')) LIKE ? OR LOWER(COALESCE(a.display_name,'')) LIKE ? OR LOWER(COALESCE(a.global_name,'')) LIKE ?)");
    params.push(like, like, like);
  }

  const ftsTerms = [];
  if (dsl.terms.length) {
    for (const tok of tokenizeQuery(dsl.terms.join(" "))) ftsTerms.push(ftsQuote(tok));
  }
  for (const phrase of dsl.phrases) {
    const ptoks = tokenizeQuery(phrase);
    if (ptoks.length) {
      ftsTerms.push(ptoks.map(ftsQuote).join(" "));
    } else {
      const like = `%${phrase}%`;
      where.push("(t.title LIKE ? OR t.first_message_excerpt LIKE ?)");
      params.push(like, like);
    }
  }
  if (ftsTerms.length) {
    where.push("t.rowid IN (SELECT rowid FROM thread_fts WHERE thread_fts MATCH ?)");
    params.push(ftsTerms.join(" AND "));
  }

  const excParts = [...dsl.excludes];
  if (q.exclude_keywords) {
    excParts.push(...String(q.exclude_keywords).replace(/,/g, " ").split(/\s+/).filter(Boolean));
  }
  for (const excKw of excParts) {
    const like = `%${excKw}%`;
    where.push("(t.title NOT LIKE ? AND t.first_message_excerpt NOT LIKE ?)");
    params.push(like, like);
  }

  const whereSql = where.length ? `WHERE ${where.join(" AND ")}` : "";
  const countRow = await env.DB.prepare(
    `SELECT COUNT(*) AS cnt FROM threads t LEFT JOIN authors a ON a.author_id = t.author_id ${whereSql}`,
  ).bind(...params).first();
  const total = Number(countRow?.cnt || 0);

  const dir = q.sort_order === "asc" ? "ASC" : "DESC";
  const sortMethod = q.sort_method || s.default_sort_method;
  const sortMap = {
    created_at: "t.created_at",
    last_active: "t.last_active_at",
    reaction_count: "t.reaction_count",
    reply_count: "t.reply_count",
    updated_at: "t.updated_at",
  };

  let rows;
  if (sortMethod === "comprehensive") {
    const poolSize = Math.min(s.ucb_pool_size, Math.max(limit + offset, 120));
    const res = await env.DB.prepare(
      `SELECT t.thread_id, t.guild_id, t.channel_id, t.author_id, t.title, t.created_at, t.last_active_at,
              t.reaction_count, t.reply_count, t.display_count, t.first_message_excerpt,
              t.thumbnail_urls_json, t.cover_key, t.has_card, t.is_rebuild, t.rebuild_status, t.is_deleted,
              a.name AS a_name, a.global_name AS a_global_name, a.display_name AS a_display_name, a.avatar_url AS a_avatar_url
       FROM threads t LEFT JOIN authors a ON a.author_id = t.author_id
       ${whereSql}
       ORDER BY t.reaction_count DESC, t.last_active_at DESC
       LIMIT ?`,
    ).bind(...params, poolSize).all();
    const pool = res.results || [];
    const totalDisp = pool.reduce((acc, r) => acc + Math.max(1, Number(r.display_count || 0)), 1);
    const ranked = pool.map((r) => ({
      score: computeUcb1(r.reaction_count, r.display_count, totalDisp, s.ucb_strength_weight, s.ucb_exploration_factor),
      row: r,
    }));
    ranked.sort((a, b) => (dir === "DESC" ? b.score - a.score : a.score - b.score));
    rows = ranked.slice(offset, offset + limit).map((x) => x.row);
  } else {
    const orderCol = sortMap[sortMethod] || "t.last_active_at";
    const res = await env.DB.prepare(
      `SELECT t.thread_id, t.guild_id, t.channel_id, t.author_id, t.title, t.created_at, t.last_active_at,
              t.reaction_count, t.reply_count, t.display_count, t.first_message_excerpt,
              t.thumbnail_urls_json, t.cover_key, t.has_card, t.is_rebuild, t.rebuild_status, t.is_deleted,
              a.name AS a_name, a.global_name AS a_global_name, a.display_name AS a_display_name, a.avatar_url AS a_avatar_url
       FROM threads t LEFT JOIN authors a ON a.author_id = t.author_id
       ${whereSql}
       ORDER BY ${orderCol} ${dir}, t.thread_id DESC
       LIMIT ? OFFSET ?`,
    ).bind(...params, limit, offset).all();
    rows = res.results || [];
  }

  const tagMap = await fetchTagsByThreadIds(env.DB, rows.map((r) => String(r.thread_id)));
  const results = rows.map((r) => formatThreadSummary(r, tagMap.get(String(r.thread_id)) || [], resolved.chToVirtual));

  const availLimit = s.available_tags_limit;
  const availSql = resolved.effectiveChannels.length
    ? `SELECT tt.tag_name, COUNT(*) AS cnt FROM thread_tags tt JOIN threads t ON t.thread_id = tt.thread_id WHERE t.is_deleted = 0 AND t.channel_id IN (${resolved.effectiveChannels.map(() => "?").join(",")}) GROUP BY tt.tag_name ORDER BY cnt DESC LIMIT ?`
    : "SELECT tt.tag_name, COUNT(*) AS cnt FROM thread_tags tt JOIN threads t ON t.thread_id = tt.thread_id WHERE t.is_deleted = 0 GROUP BY tt.tag_name ORDER BY cnt DESC LIMIT ?";
  const availParams = resolved.effectiveChannels.length ? [...resolved.effectiveChannels, availLimit] : [availLimit];
  const availRows = await env.DB.prepare(availSql).bind(...availParams).all();
  const available_tags = (availRows.results || []).map((r) => String(r.tag_name));

  return jsonResponse({ total, limit, offset, results, available_tags, virtual_tags: resolved.virtualTags }, 200, request, env);
}

async function handlePersonalRoutes(url, request, env, principal, runtimeCfg) {
  const db = env.DB;
  const uid = String(principal.subject);
  const path = url.pathname;
  const method = request.method;
  const defaultMarkers = runtimeCfg.settings.default_exemption_markers;

  if ((path === "/v1/booklist/list/page" || path === "/v1/booklist/list/my") && method === "GET") {
    const isMy = path.endsWith("/my");
    const limit = Math.min(100, Math.max(1, Number(url.searchParams.get("limit") || 50)));
    const offset = Math.max(0, Number(url.searchParams.get("offset") || 0));
    const searchByCollect = url.searchParams.get("search_by_collect") === "true";
    const kw = (url.searchParams.get("keywords") || "").trim();
    const incTid = (url.searchParams.get("included_thread_id") || "").trim();
    const where = [];
    const params = [];
    if (isMy) { where.push("b.owner_id = ?"); params.push(uid); }
    else if (searchByCollect) {
      where.push("EXISTS (SELECT 1 FROM user_collections c WHERE c.user_id = ? AND c.target_type = 2 AND c.target_id = b.booklist_id)");
      params.push(uid);
    } else {
      where.push("b.is_public = 1");
    }
    if (kw) { where.push("(b.title LIKE ? OR COALESCE(b.description,'') LIKE ?)"); params.push(`%${kw}%`, `%${kw}%`); }
    if (incTid) {
      where.push("EXISTS (SELECT 1 FROM booklist_items bi WHERE bi.booklist_id = b.booklist_id AND bi.thread_id = ?)");
      params.push(incTid);
    }
    const whereSql = where.length ? `WHERE ${where.join(" AND ")}` : "";
    const countRow = await db.prepare(`SELECT COUNT(*) AS cnt FROM booklists b ${whereSql}`).bind(...params).first();
    const sortMap = { "1": "b.item_count", "2": "b.view_count", "3": "b.collection_count", "4": "b.created_at", "5": "b.updated_at" };
    const col = sortMap[url.searchParams.get("sort_method") || (isMy ? "5" : "4")] || "b.updated_at";
    const dir = url.searchParams.get("sort_order") === "asc" ? "ASC" : "DESC";
    const res = await db.prepare(`SELECT b.* FROM booklists b ${whereSql} ORDER BY ${col} ${dir} LIMIT ? OFFSET ?`).bind(...params, limit, offset).all();
    const cRes = await db.prepare("SELECT target_id FROM user_collections WHERE user_id = ? AND target_type = 2").bind(uid).all();
    const collected = new Set((cRes.results || []).map((r) => String(r.target_id)));
    return jsonResponse({ total: Number(countRow?.cnt || 0), limit, offset, items: (res.results || []).map((r) => mapBooklistRow(r, collected.has(String(r.booklist_id)))) }, 200, request, env);
  }

  if (path === "/v1/booklist/save" && method === "POST") {
    const body = await request.json();
    const title = String(body.title || "").trim();
    if (!title) return jsonResponse({ detail: "title is required" }, 400, request, env);
    const bid = `bl-${crypto.randomUUID().replace(/-/g, "").slice(0, 12)}`;
    const now = nowIso();
    await db.prepare(
      "INSERT INTO booklists (booklist_id, owner_id, title, description, cover_image_url, is_public, display_type, item_count, collection_count, view_count, created_at, updated_at) VALUES (?,?,?,?,?,?,?,0,0,0,?,?)",
    ).bind(bid, uid, title, body.description || null, body.cover_image_url || null, body.is_public ? 1 : 0, Number(body.display_type || 1), now, now).run();
    const row = await db.prepare("SELECT * FROM booklists WHERE booklist_id = ?").bind(bid).first();
    return jsonResponse(mapBooklistRow(row, false), 200, request, env);
  }

  if (path.startsWith("/v1/booklist/detail/") && method === "GET") {
    const bid = decodeURIComponent(path.slice("/v1/booklist/detail/".length));
    const row = await db.prepare("SELECT * FROM booklists WHERE booklist_id = ?").bind(bid).first();
    if (!row || (!row.is_public && String(row.owner_id) !== uid)) return jsonResponse({ detail: "Not found" }, 404, request, env);
    await db.prepare("UPDATE booklists SET view_count = view_count + 1 WHERE booklist_id = ?").bind(bid).run();
    const cRow = await db.prepare("SELECT 1 FROM user_collections WHERE user_id = ? AND target_type = 2 AND target_id = ?").bind(uid, bid).first();
    return jsonResponse(mapBooklistRow({ ...row, view_count: Number(row.view_count || 0) + 1 }, Boolean(cRow)), 200, request, env);
  }

  if (path.startsWith("/v1/booklist/update/") && method === "PUT") {
    const bid = decodeURIComponent(path.slice("/v1/booklist/update/".length));
    const row = await db.prepare("SELECT * FROM booklists WHERE booklist_id = ?").bind(bid).first();
    if (!row || String(row.owner_id) !== uid) return jsonResponse({ detail: "Not found" }, 404, request, env);
    const body = await request.json();
    const sets = ["updated_at = ?"];
    const params = [nowIso()];
    for (const k of ["title", "description", "cover_image_url", "is_public", "display_type"]) {
      if (k in body) {
        sets.push(`${k} = ?`);
        params.push(k === "is_public" ? (body[k] ? 1 : 0) : body[k]);
      }
    }
    params.push(bid);
    await db.prepare(`UPDATE booklists SET ${sets.join(", ")} WHERE booklist_id = ?`).bind(...params).run();
    const updated = await db.prepare("SELECT * FROM booklists WHERE booklist_id = ?").bind(bid).first();
    return jsonResponse(mapBooklistRow(updated, false), 200, request, env);
  }

  if (path.startsWith("/v1/booklist/delete/") && method === "DELETE") {
    const bid = decodeURIComponent(path.slice("/v1/booklist/delete/".length));
    const row = await db.prepare("SELECT owner_id FROM booklists WHERE booklist_id = ?").bind(bid).first();
    if (!row || String(row.owner_id) !== uid) return jsonResponse({ detail: "Not found" }, 404, request, env);
    await db.batch([
      db.prepare("DELETE FROM booklist_items WHERE booklist_id = ?").bind(bid),
      db.prepare("DELETE FROM user_collections WHERE target_type = 2 AND target_id = ?").bind(bid),
      db.prepare("DELETE FROM booklists WHERE booklist_id = ?").bind(bid),
    ]);
    return jsonResponse({ ok: true }, 200, request, env);
  }

  if (path.startsWith("/v1/booklist/item/page/") && method === "GET") {
    const bid = decodeURIComponent(path.slice("/v1/booklist/item/page/".length));
    const bl = await db.prepare("SELECT * FROM booklists WHERE booklist_id = ?").bind(bid).first();
    if (!bl || (!bl.is_public && String(bl.owner_id) !== uid)) return jsonResponse({ detail: "Not found" }, 404, request, env);
    const limit = Math.min(100, Math.max(1, Number(url.searchParams.get("limit") || 50)));
    const offset = Math.max(0, Number(url.searchParams.get("offset") || 0));
    const order = Number(bl.display_type) === 2 ? "bi.display_order ASC, bi.added_at DESC" : "bi.added_at DESC";
    const totalRow = await db.prepare("SELECT COUNT(*) AS cnt FROM booklist_items WHERE booklist_id = ?").bind(bid).first();
    const res = await db.prepare(
      `SELECT bi.*, t.channel_id, t.title, t.created_at, t.last_active_at, t.reaction_count, t.reply_count,
              t.thumbnail_urls_json, t.first_message_excerpt, a.author_id, a.name AS a_name,
              a.global_name AS a_global_name, a.display_name AS a_display_name, a.avatar_url AS a_avatar_url
       FROM booklist_items bi
       LEFT JOIN threads t ON t.thread_id = bi.thread_id
       LEFT JOIN authors a ON a.author_id = t.author_id
       WHERE bi.booklist_id = ? ORDER BY ${order} LIMIT ? OFFSET ?`,
    ).bind(bid, limit, offset).all();
    const cRes = await db.prepare("SELECT target_id FROM user_collections WHERE user_id = ? AND target_type = 1").bind(uid).all();
    const collected = new Set((cRes.results || []).map((r) => String(r.target_id)));
    const items = (res.results || []).map((r) => ({
      booklist_item_id: String(r.item_id),
      item_id: String(r.item_id),
      booklist_id: String(r.booklist_id),
      thread_id: String(r.thread_id),
      channel_id: String(r.channel_id || ""),
      title: String(r.title || `帖子 ${r.thread_id}`),
      author: r.author_id ? { author_id: String(r.author_id), name: String(r.a_name || ""), global_name: r.a_global_name || null, display_name: String(r.a_display_name || ""), avatar_url: r.a_avatar_url || null } : null,
      created_at: r.created_at,
      last_active_at: r.last_active_at,
      reaction_count: Number(r.reaction_count || 0),
      reply_count: Number(r.reply_count || 0),
      thumbnail_urls: safeJsonParse(r.thumbnail_urls_json, []),
      first_message_excerpt: String(r.first_message_excerpt || ""),
      comment: r.comment || null,
      display_order: Number(r.display_order || 0),
      added_at: String(r.added_at),
      collected_flag: collected.has(String(r.thread_id)),
    }));
    return jsonResponse({ total: Number(totalRow?.cnt || 0), limit, offset, items, booklist: mapBooklistRow(bl) }, 200, request, env);
  }

  if (path.startsWith("/v1/booklist/item/save/") && method === "POST") {
    const bid = decodeURIComponent(path.slice("/v1/booklist/item/save/".length));
    const bl = await db.prepare("SELECT owner_id FROM booklists WHERE booklist_id = ?").bind(bid).first();
    if (!bl || String(bl.owner_id) !== uid) return jsonResponse({ detail: "Not found" }, 404, request, env);
    const body = await request.json();
    const now = nowIso();
    const stmts = [];
    for (const [i, item] of (body.items || []).entries()) {
      const tid = String(item?.thread_id || "").trim();
      if (!tid) continue;
      const iid = `bi-${crypto.randomUUID().replace(/-/g, "").slice(0, 12)}`;
      stmts.push(
        db.prepare(
          "INSERT INTO booklist_items (item_id, booklist_id, thread_id, comment, display_order, added_at) VALUES (?,?,?,?,?,?) ON CONFLICT(booklist_id, thread_id) DO UPDATE SET comment = COALESCE(excluded.comment, booklist_items.comment), display_order = COALESCE(excluded.display_order, booklist_items.display_order)",
        ).bind(iid, bid, tid, item.comment || null, Number(item.display_order ?? i), now),
      );
    }
    await runInBatches(db, stmts);
    await db.prepare("UPDATE booklists SET item_count = (SELECT COUNT(*) FROM booklist_items WHERE booklist_id = ?), updated_at = ? WHERE booklist_id = ?").bind(bid, now, bid).run();
    return jsonResponse({ ok: true, added: stmts.length }, 200, request, env);
  }

  if (path.startsWith("/v1/booklist/item/update/") && method === "PATCH") {
    const iid = decodeURIComponent(path.slice("/v1/booklist/item/update/".length));
    const row = await db.prepare("SELECT bi.*, b.owner_id FROM booklist_items bi JOIN booklists b ON b.booklist_id = bi.booklist_id WHERE bi.item_id = ?").bind(iid).first();
    if (!row || String(row.owner_id) !== uid) return jsonResponse({ detail: "Not found" }, 404, request, env);
    const body = await request.json();
    await db.prepare("UPDATE booklist_items SET comment = COALESCE(?, comment), display_order = COALESCE(?, display_order) WHERE item_id = ?")
      .bind(body.comment ?? null, body.display_order ?? null, iid).run();
    const updated = await db.prepare("SELECT * FROM booklist_items WHERE item_id = ?").bind(iid).first();
    return jsonResponse(updated, 200, request, env);
  }

  if (path.startsWith("/v1/booklist/item/delete/") && method === "DELETE") {
    const bid = decodeURIComponent(path.slice("/v1/booklist/item/delete/".length));
    const bl = await db.prepare("SELECT owner_id FROM booklists WHERE booklist_id = ?").bind(bid).first();
    if (!bl || String(bl.owner_id) !== uid) return jsonResponse({ detail: "Not found" }, 404, request, env);
    const body = await request.json();
    const tids = asStrList(body.thread_ids);
    if (tids.length) {
      const stmts = tids.map((tid) => db.prepare("DELETE FROM booklist_items WHERE booklist_id = ? AND thread_id = ?").bind(bid, tid));
      await runInBatches(db, stmts);
      await db.prepare("UPDATE booklists SET item_count = (SELECT COUNT(*) FROM booklist_items WHERE booklist_id = ?), updated_at = ? WHERE booklist_id = ?").bind(bid, nowIso(), bid).run();
    }
    return jsonResponse({ ok: true, removed: tids.length }, 200, request, env);
  }

  if (path === "/v1/collections" && method === "GET") {
    const tt = url.searchParams.get("target_type");
    const res = tt === "1" || tt === "2"
      ? await db.prepare("SELECT * FROM user_collections WHERE user_id = ? AND target_type = ? ORDER BY created_at DESC").bind(uid, Number(tt)).all()
      : await db.prepare("SELECT * FROM user_collections WHERE user_id = ? ORDER BY created_at DESC").bind(uid).all();
    const rows = res.results || [];
    const threadIds = rows.filter((r) => Number(r.target_type) === 1).map((r) => String(r.target_id));
    const blIds = rows.filter((r) => Number(r.target_type) === 2).map((r) => String(r.target_id));
    const tMap = new Map();
    if (threadIds.length) {
      const tRows = await queryAllInChunks(
        db,
        (ph) => `SELECT thread_id, channel_id, guild_id, title, reaction_count, reply_count, created_at, last_active_at, first_message_excerpt, thumbnail_urls_json FROM threads WHERE thread_id IN (${ph})`,
        threadIds,
      );
      for (const t of tRows) tMap.set(String(t.thread_id), { ...t, thumbnail_urls: safeJsonParse(t.thumbnail_urls_json, []) });
    }
    const bMap = new Map();
    if (blIds.length) {
      const bRows = await queryAllInChunks(
        db,
        (ph) => `SELECT * FROM booklists WHERE booklist_id IN (${ph})`,
        blIds,
      );
      for (const b of bRows) bMap.set(String(b.booklist_id), mapBooklistRow(b, true));
    }
    const items = rows.map((r) => ({
      user_id: String(r.user_id),
      target_type: Number(r.target_type),
      target_id: String(r.target_id),
      note: r.note || null,
      created_at: String(r.created_at),
      thread: Number(r.target_type) === 1 ? tMap.get(String(r.target_id)) || null : undefined,
      booklist: Number(r.target_type) === 2 ? bMap.get(String(r.target_id)) || null : undefined,
    }));
    return jsonResponse({ items, total: items.length }, 200, request, env);
  }

  if (path === "/v1/collections" && method === "POST") {
    const body = await request.json();
    const tid = String(body.target_id || "").trim();
    if (!tid) return jsonResponse({ detail: "target_id required" }, 400, request, env);
    const ttype = Number(body.target_type || 1) === 2 ? 2 : 1;
    const now = nowIso();
    await db.prepare(
      "INSERT INTO user_collections (user_id, target_type, target_id, note, created_at) VALUES (?,?,?,?,?) ON CONFLICT(user_id, target_type, target_id) DO UPDATE SET note = excluded.note",
    ).bind(uid, ttype, tid, body.note || null, now).run();
    if (ttype === 2) {
      await db.prepare("UPDATE booklists SET collection_count = (SELECT COUNT(*) FROM user_collections WHERE target_type = 2 AND target_id = ?) WHERE booklist_id = ?").bind(tid, tid).run();
    }
    return jsonResponse({ user_id: uid, target_type: ttype, target_id: tid, note: body.note || null, created_at: now }, 200, request, env);
  }

  if (path.startsWith("/v1/collections/") && method === "DELETE") {
    const parts = path.slice("/v1/collections/".length).split("/");
    const ttype = Number(parts[0] || 1) === 2 ? 2 : 1;
    const tid = decodeURIComponent(parts.slice(1).join("/"));
    await db.prepare("DELETE FROM user_collections WHERE user_id = ? AND target_type = ? AND target_id = ?").bind(uid, ttype, tid).run();
    if (ttype === 2) {
      await db.prepare("UPDATE booklists SET collection_count = (SELECT COUNT(*) FROM user_collections WHERE target_type = 2 AND target_id = ?) WHERE booklist_id = ?").bind(tid, tid).run();
    }
    return jsonResponse({ ok: true }, 200, request, env);
  }

  if (path === "/v1/follows" && method === "GET") {
    const res = await db.prepare(
      `SELECT f.followed_at, f.last_viewed_at, f.thread_id, t.guild_id, t.channel_id, t.title,
              t.created_at, t.last_active_at, t.latest_update_at, t.latest_update_link,
              t.reaction_count, t.reply_count, t.first_message_excerpt, t.thumbnail_urls_json,
              a.author_id, a.name AS a_name, a.global_name AS a_global_name, a.display_name AS a_display_name, a.avatar_url AS a_avatar_url
       FROM thread_follows f
       LEFT JOIN threads t ON t.thread_id = f.thread_id
       LEFT JOIN authors a ON a.author_id = t.author_id
       WHERE f.user_id = ? ORDER BY COALESCE(t.latest_update_at, t.last_active_at, f.followed_at) DESC`,
    ).bind(uid).all();
    const rows = res.results || [];
    const tagMap = await fetchTagsByThreadIds(db, rows.map((r) => String(r.thread_id)));
    const threads = rows.map((r) => {
      const latest = r.latest_update_at || r.last_active_at;
      const hasUpdate = Boolean(latest && r.last_viewed_at && String(latest) > String(r.last_viewed_at));
      return {
        ...formatThreadSummary(r, tagMap.get(String(r.thread_id)) || []),
        latest_update_at: r.latest_update_at || null,
        latest_update_link: r.latest_update_link || null,
        followed_at: String(r.followed_at),
        last_viewed_at: r.last_viewed_at || null,
        has_update: hasUpdate,
      };
    });
    return jsonResponse({ total: threads.length, threads }, 200, request, env);
  }

  if (path === "/v1/follows/unread" && method === "GET") {
    const row = await db.prepare(
      "SELECT COUNT(*) AS cnt FROM thread_follows f JOIN threads t ON t.thread_id = f.thread_id WHERE f.user_id = ? AND f.last_viewed_at IS NOT NULL AND COALESCE(t.latest_update_at, t.last_active_at, '') > f.last_viewed_at",
    ).bind(uid).first();
    return jsonResponse({ unread_count: Number(row?.cnt || 0) }, 200, request, env);
  }

  if (path === "/v1/follows" && method === "POST") {
    const body = await request.json();
    const tid = String(body.thread_id || "").trim();
    if (!tid) return jsonResponse({ detail: "thread_id required" }, 400, request, env);
    const now = nowIso();
    await db.prepare("INSERT INTO thread_follows (user_id, thread_id, followed_at, last_viewed_at) VALUES (?,?,?,?) ON CONFLICT(user_id, thread_id) DO NOTHING").bind(uid, tid, now, now).run();
    return jsonResponse({ user_id: uid, thread_id: tid, followed_at: now, last_viewed_at: now }, 200, request, env);
  }

  if (path === "/v1/follows/mark-viewed" && method === "POST") {
    await db.prepare("UPDATE thread_follows SET last_viewed_at = ? WHERE user_id = ?").bind(nowIso(), uid).run();
    return jsonResponse({ ok: true }, 200, request, env);
  }

  if (path.startsWith("/v1/follows/") && method === "DELETE") {
    const tid = decodeURIComponent(path.slice("/v1/follows/".length));
    await db.prepare("DELETE FROM thread_follows WHERE user_id = ? AND thread_id = ?").bind(uid, tid).run();
    return jsonResponse({ ok: true }, 200, request, env);
  }

  if (path === "/v1/preferences" && method === "GET") {
    const gid = String(url.searchParams.get("guild_id") || "0");
    const row = await db.prepare("SELECT * FROM user_search_preferences WHERE user_id = ? AND guild_id = ?").bind(uid, gid).first();
    return jsonResponse(mapPrefsRow(row, uid, gid, defaultMarkers), 200, request, env);
  }

  if (path === "/v1/preferences" && method === "PUT") {
    const gid = String(url.searchParams.get("guild_id") || "0");
    const body = await request.json();
    const cur = mapPrefsRow(await db.prepare("SELECT * FROM user_search_preferences WHERE user_id = ? AND guild_id = ?").bind(uid, gid).first(), uid, gid, defaultMarkers);
    const m = { ...cur, ...body, user_id: uid, guild_id: gid };
    await db.prepare(
      `INSERT INTO user_search_preferences (
        user_id, guild_id, preferred_channels_json, include_authors_json, exclude_authors_json,
        created_after, created_before, active_after, active_before, include_tags_json, exclude_tags_json,
        include_keywords, exclude_keywords, exclude_keyword_exemption_markers_json,
        preview_image_mode, results_per_page, sort_method, custom_base_sort
      ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
      ON CONFLICT(user_id, guild_id) DO UPDATE SET
        preferred_channels_json=excluded.preferred_channels_json, include_authors_json=excluded.include_authors_json,
        exclude_authors_json=excluded.exclude_authors_json, created_after=excluded.created_after,
        created_before=excluded.created_before, active_after=excluded.active_after, active_before=excluded.active_before,
        include_tags_json=excluded.include_tags_json, exclude_tags_json=excluded.exclude_tags_json,
        include_keywords=excluded.include_keywords, exclude_keywords=excluded.exclude_keywords,
        exclude_keyword_exemption_markers_json=excluded.exclude_keyword_exemption_markers_json,
        preview_image_mode=excluded.preview_image_mode, results_per_page=excluded.results_per_page,
        sort_method=excluded.sort_method, custom_base_sort=excluded.custom_base_sort`,
    ).bind(
      uid, gid, JSON.stringify(asStrList(m.preferred_channels)), JSON.stringify(asStrList(m.include_authors)),
      JSON.stringify(asStrList(m.exclude_authors)), m.created_after || null, m.created_before || null,
      m.active_after || null, m.active_before || null, JSON.stringify(asStrList(m.include_tags)),
      JSON.stringify(asStrList(m.exclude_tags)), String(m.include_keywords || ""), String(m.exclude_keywords || ""),
      JSON.stringify(asStrList(m.exclude_keyword_exemption_markers)), String(m.preview_image_mode || "thumbnail"),
      Math.max(1, Math.min(100, Number(m.results_per_page || 20))), String(m.sort_method || runtimeCfg.settings.default_sort_method),
      String(m.custom_base_sort || runtimeCfg.settings.default_sort_method),
    ).run();
    return jsonResponse(m, 200, request, env);
  }

  if (path === "/v1/update-preferences" && method === "GET") {
    const res = await db.prepare("SELECT * FROM user_update_preferences WHERE user_id = ?").bind(uid).all();
    return jsonResponse({ items: (res.results || []).map((r) => ({ user_id: String(r.user_id), thread_id: String(r.thread_id), auto_sync: Boolean(r.auto_sync), no_remind: Boolean(r.no_remind) })) }, 200, request, env);
  }

  if (path.startsWith("/v1/update-preferences/") && method === "PUT") {
    const tid = decodeURIComponent(path.slice("/v1/update-preferences/".length));
    const body = await request.json();
    await db.prepare("INSERT INTO user_update_preferences (user_id, thread_id, auto_sync, no_remind) VALUES (?,?,?,?) ON CONFLICT(user_id, thread_id) DO UPDATE SET auto_sync=excluded.auto_sync, no_remind=excluded.no_remind")
      .bind(uid, tid, body.auto_sync ? 1 : 0, body.no_remind ? 1 : 0).run();
    return jsonResponse({ user_id: uid, thread_id: tid, auto_sync: Boolean(body.auto_sync), no_remind: Boolean(body.no_remind) }, 200, request, env);
  }

  if (path === "/v1/banner/list" && method === "GET") {
    const scope = url.searchParams.get("scope");
    const res = scope && scope !== "global"
      ? await db.prepare("SELECT * FROM banner_items WHERE status = 'approved' AND (target_scope = 'global' OR target_scope = ?) ORDER BY display_order ASC, created_at DESC").bind(scope).all()
      : await db.prepare("SELECT * FROM banner_items WHERE status = 'approved' ORDER BY display_order ASC, created_at DESC").all();
    return jsonResponse({ items: res.results || [] }, 200, request, env);
  }

  if (path === "/v1/banner/apply" && method === "POST") {
    const body = await request.json();
    const tid = String(body.thread_id || "").trim();
    const cover = String(body.cover_image_url || "").trim();
    if (!tid || !cover) return jsonResponse({ detail: "thread_id and cover_image_url required" }, 400, request, env);
    const bid = `bn-${crypto.randomUUID().replace(/-/g, "").slice(0, 12)}`;
    const bannerStatus = isAdmin(principal) ? "approved" : "pending";
    await db.prepare("INSERT INTO banner_items (banner_id, thread_id, title, cover_image_url, target_scope, applicant_id, status, display_order, created_at) VALUES (?,?,?,?,?,?,?,?,?)")
      .bind(bid, tid, String(body.title || ""), cover, String(body.target_scope || "global"), uid, bannerStatus, 0, nowIso()).run();
    return jsonResponse({
      success: true,
      message: bannerStatus === "approved" ? "已添加 Banner" : "已提交 Banner 申请，等待管理员审核",
      status: bannerStatus,
      application_id: bid,
      banner_id: bid,
    }, 200, request, env);
  }

  if (path === "/v1/data/export" && method === "GET") {
    const scope = url.searchParams.get("scope") || "personal";
    const admin = isAdmin(principal);
    if (["all", "index", "banners"].includes(scope) && !admin) {
      return jsonResponse({ detail: "Admin privilege required" }, 403, request, env);
    }
    const d = {};
    if (["all", "personal", "booklists"].includes(scope)) {
      const bls = (await db.prepare("SELECT * FROM booklists WHERE owner_id = ? OR is_public = 1 ORDER BY created_at ASC").bind(uid).all()).results || [];
      d.booklists = bls.map((r) => mapBooklistRow(r));
      const ids = d.booklists.map((b) => b.booklist_id);
      d.booklist_items = ids.length
        ? await queryAllInChunks(db, (ph) => `SELECT * FROM booklist_items WHERE booklist_id IN (${ph}) ORDER BY display_order ASC`, ids)
        : [];
    }
    if (["all", "personal", "collections"].includes(scope)) {
      d.user_collections = (await db.prepare("SELECT * FROM user_collections WHERE user_id = ? ORDER BY created_at ASC").bind(uid).all()).results || [];
    }
    if (["all", "personal", "follows"].includes(scope)) {
      d.thread_follows = (await db.prepare("SELECT * FROM thread_follows WHERE user_id = ? ORDER BY followed_at ASC").bind(uid).all()).results || [];
    }
    if (["all", "personal", "preferences"].includes(scope)) {
      const pr = await db.prepare("SELECT * FROM user_search_preferences WHERE user_id = ?").bind(uid).all();
      d.user_search_preferences = (pr.results || []).map((r) => mapPrefsRow(r, uid, String(r.guild_id), defaultMarkers));
      const upr = await db.prepare("SELECT * FROM user_update_preferences WHERE user_id = ?").bind(uid).all();
      d.user_update_preferences = (upr.results || []).map((r) => ({ user_id: String(r.user_id), thread_id: String(r.thread_id), auto_sync: Boolean(r.auto_sync), no_remind: Boolean(r.no_remind) }));
    }
    if (admin && ["all", "banners"].includes(scope)) {
      d.banners = (await db.prepare("SELECT * FROM banner_items ORDER BY display_order ASC").all()).results || [];
    }
    if (admin && ["all", "index"].includes(scope)) {
      d.channels = (await db.prepare("SELECT * FROM channels ORDER BY channel_id ASC").all()).results || [];
      d.authors = (await db.prepare("SELECT * FROM authors ORDER BY author_id ASC").all()).results || [];
      const tRows = (await db.prepare("SELECT * FROM threads ORDER BY thread_id ASC").all()).results || [];
      const tTags = await fetchTagsByThreadIds(db, tRows.map((t) => String(t.thread_id)));
      d.threads = tRows.map((t) => formatThreadSummary(t, tTags.get(String(t.thread_id)) || []));
    }
    if (admin && scope === "all") {
      // Non-secret runtime configuration only (never exports DISCORD_TOKEN, API_TOKEN, or webhook URLs).
      const { token_configured: _tc, alert_webhook_configured: _ac, heartbeat_configured: _hc, ...safeCfg } = runtimeCfg;
      d.sync_config = safeCfg;
    }
    return jsonResponse({ format: BACKUP_FORMAT, compatible_with: COMPATIBLE_FORMATS, exported_at: nowIso(), scope, data: d }, 200, request, env);
  }

  if (path === "/v1/data/import" && method === "POST") {
    const mode = url.searchParams.get("mode") === "replace" ? "replace" : "merge";
    const remapOwner = url.searchParams.get("remap_owner") !== "false";
    const raw = await request.json();
    const norm = normalizeBackup(raw, remapOwner ? uid : null, defaultMarkers);
    const admin = isAdmin(principal);
    if (!admin && (norm.sync_config || norm.banners.length)) {
      return jsonResponse({ detail: "Admin privilege required to import sync_config or banners" }, 403, request, env);
    }
    const stmts = [];
    if (mode === "replace") {
      if (norm.booklists.length || norm.booklist_items.length) {
        stmts.push(db.prepare("DELETE FROM booklist_items WHERE booklist_id IN (SELECT booklist_id FROM booklists WHERE owner_id = ?)").bind(uid));
        stmts.push(db.prepare("DELETE FROM booklists WHERE owner_id = ?").bind(uid));
      }
      if (norm.user_collections.length) stmts.push(db.prepare("DELETE FROM user_collections WHERE user_id = ?").bind(uid));
      if (norm.thread_follows.length) stmts.push(db.prepare("DELETE FROM thread_follows WHERE user_id = ?").bind(uid));
      if (norm.user_search_preferences.length) stmts.push(db.prepare("DELETE FROM user_search_preferences WHERE user_id = ?").bind(uid));
      if (norm.user_update_preferences.length) stmts.push(db.prepare("DELETE FROM user_update_preferences WHERE user_id = ?").bind(uid));
      if (admin && norm.banners.length) stmts.push(db.prepare("DELETE FROM banner_items WHERE applicant_id = ?").bind(uid));
    }
    for (const b of norm.booklists) {
      stmts.push(db.prepare(
        "INSERT INTO booklists (booklist_id, owner_id, title, description, cover_image_url, is_public, display_type, item_count, collection_count, view_count, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(booklist_id) DO UPDATE SET title=excluded.title, description=excluded.description, cover_image_url=excluded.cover_image_url, is_public=excluded.is_public, display_type=excluded.display_type, updated_at=excluded.updated_at",
      ).bind(b.booklist_id, b.owner_id, b.title, b.description, b.cover_image_url, b.is_public, b.display_type, b.item_count, b.collection_count, b.view_count, b.created_at, b.updated_at));
    }
    for (const bi of norm.booklist_items) {
      stmts.push(db.prepare(
        "INSERT INTO booklist_items (item_id, booklist_id, thread_id, comment, display_order, added_at) VALUES (?,?,?,?,?,?) ON CONFLICT(booklist_id, thread_id) DO UPDATE SET comment=excluded.comment, display_order=excluded.display_order",
      ).bind(bi.item_id, bi.booklist_id, bi.thread_id, bi.comment, bi.display_order, bi.added_at));
    }
    for (const c of norm.user_collections) {
      stmts.push(db.prepare(
        "INSERT INTO user_collections (user_id, target_type, target_id, note, created_at) VALUES (?,?,?,?,?) ON CONFLICT(user_id, target_type, target_id) DO UPDATE SET note=excluded.note",
      ).bind(c.user_id, c.target_type, c.target_id, c.note, c.created_at));
    }
    for (const f of norm.thread_follows) {
      stmts.push(db.prepare(
        "INSERT INTO thread_follows (user_id, thread_id, followed_at, last_viewed_at) VALUES (?,?,?,?) ON CONFLICT(user_id, thread_id) DO UPDATE SET last_viewed_at=COALESCE(excluded.last_viewed_at, thread_follows.last_viewed_at)",
      ).bind(f.user_id, f.thread_id, f.followed_at, f.last_viewed_at));
    }
    for (const p of norm.user_search_preferences) {
      stmts.push(db.prepare(
        `INSERT INTO user_search_preferences (
          user_id, guild_id, preferred_channels_json, include_authors_json, exclude_authors_json,
          created_after, created_before, active_after, active_before, include_tags_json, exclude_tags_json,
          include_keywords, exclude_keywords, exclude_keyword_exemption_markers_json,
          preview_image_mode, results_per_page, sort_method, custom_base_sort
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(user_id, guild_id) DO UPDATE SET
          preferred_channels_json=excluded.preferred_channels_json,
          include_authors_json=excluded.include_authors_json,
          exclude_authors_json=excluded.exclude_authors_json,
          created_after=excluded.created_after,
          created_before=excluded.created_before,
          active_after=excluded.active_after,
          active_before=excluded.active_before,
          include_tags_json=excluded.include_tags_json,
          exclude_tags_json=excluded.exclude_tags_json,
          include_keywords=excluded.include_keywords,
          exclude_keywords=excluded.exclude_keywords,
          exclude_keyword_exemption_markers_json=excluded.exclude_keyword_exemption_markers_json,
          preview_image_mode=excluded.preview_image_mode,
          results_per_page=excluded.results_per_page,
          sort_method=excluded.sort_method,
          custom_base_sort=excluded.custom_base_sort`,
      ).bind(
        p.user_id, p.guild_id, JSON.stringify(p.preferred_channels), JSON.stringify(p.include_authors),
        JSON.stringify(p.exclude_authors), p.created_after, p.created_before, p.active_after, p.active_before,
        JSON.stringify(p.include_tags), JSON.stringify(p.exclude_tags), p.include_keywords, p.exclude_keywords,
        JSON.stringify(p.exclude_keyword_exemption_markers), p.preview_image_mode, p.results_per_page,
        p.sort_method, p.custom_base_sort,
      ));
    }
    for (const u of norm.user_update_preferences) {
      stmts.push(db.prepare(
        "INSERT INTO user_update_preferences (user_id, thread_id, auto_sync, no_remind) VALUES (?,?,?,?) ON CONFLICT(user_id, thread_id) DO UPDATE SET auto_sync=excluded.auto_sync, no_remind=excluded.no_remind",
      ).bind(u.user_id, u.thread_id, u.auto_sync, u.no_remind));
    }
    for (const bn of norm.banners) {
      stmts.push(db.prepare(
        "INSERT INTO banner_items (banner_id, thread_id, title, cover_image_url, target_scope, applicant_id, status, display_order, created_at) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(banner_id) DO UPDATE SET title=excluded.title, cover_image_url=excluded.cover_image_url, target_scope=excluded.target_scope, status=excluded.status, display_order=excluded.display_order",
      ).bind(bn.banner_id, bn.thread_id, bn.title, bn.cover_image_url, bn.target_scope, bn.applicant_id, bn.status, bn.display_order, bn.created_at));
    }
    await runInBatches(db, stmts);
    if (norm.booklists.length) {
      const recountStmts = norm.booklists.map((b) =>
        db.prepare("UPDATE booklists SET item_count = (SELECT COUNT(*) FROM booklist_items WHERE booklist_id = ?), collection_count = (SELECT COUNT(*) FROM user_collections WHERE target_type = 2 AND target_id = ?) WHERE booklist_id = ?")
          .bind(b.booklist_id, b.booklist_id, b.booklist_id),
      );
      await runInBatches(db, recountStmts);
    }
    let syncConfigUpdated = false;
    if (norm.sync_config) {
      await saveSyncConfig(env, norm.sync_config);
      syncConfigUpdated = true;
    }
    const counts = {
      booklists: norm.booklists.length,
      booklist_items: norm.booklist_items.length,
      user_collections: norm.user_collections.length,
      thread_follows: norm.thread_follows.length,
      user_search_preferences: norm.user_search_preferences.length,
      user_update_preferences: norm.user_update_preferences.length,
      banners: norm.banners.length,
      sync_config: syncConfigUpdated ? 1 : 0,
    };
    return jsonResponse({ ok: true, mode, counts }, 200, request, env);
  }

  return null;
}

async function handleArchiveRoutes(url, request, env) {
  if (request.method !== "GET") return null;
  const db = env.DB;

  if (url.pathname === "/v1/archive/summary") {
    const [t, c, cv, r, s, p] = await Promise.all([
      db.prepare("SELECT COUNT(*) AS cnt FROM threads WHERE is_deleted = 0").first(),
      db.prepare("SELECT COUNT(*) AS cnt FROM cards").first().catch(() => ({ cnt: 0 })),
      db.prepare("SELECT COUNT(*) AS cnt FROM card_versions").first().catch(() => ({ cnt: 0 })),
      db.prepare("SELECT COUNT(*) AS cnt FROM reviews").first().catch(() => ({ cnt: 0 })),
      db.prepare("SELECT COUNT(*) AS cnt FROM shortlist").first().catch(() => ({ cnt: 0 })),
      db.prepare("SELECT COUNT(*) AS cnt FROM thread_pins").first().catch(() => ({ cnt: 0 })),
    ]);
    return jsonResponse({
      threads: Number(t?.cnt || 0),
      cards: Number(c?.cnt || 0),
      card_versions: Number(cv?.cnt || 0),
      reviews: Number(r?.cnt || 0),
      shortlist: Number(s?.cnt || 0),
      pins: Number(p?.cnt || 0),
    }, 200, request, env);
  }

  if (url.pathname === "/v1/cards") {
    const limit = Math.min(500, Math.max(1, Number(url.searchParams.get("limit") || 100)));
    const offset = Math.max(0, Number(url.searchParams.get("offset") || 0));
    const status = (url.searchParams.get("status") || "").trim();
    const q = (url.searchParams.get("q") || "").trim();
    const where = [];
    const params = [];
    if (status) { where.push("status = ?"); params.push(status); }
    if (q) {
      where.push("(card_name LIKE ? OR notes LIKE ? OR asset_rel_path LIKE ?)");
      const like = `%${q}%`;
      params.push(like, like, like);
    }
    const whereSql = where.length ? `WHERE ${where.join(" AND ")}` : "";
    const [totalRow, res] = await Promise.all([
      db.prepare(`SELECT COUNT(*) AS cnt FROM cards ${whereSql}`).bind(...params).first(),
      db.prepare(`SELECT * FROM cards ${whereSql} ORDER BY updated_ms DESC LIMIT ? OFFSET ?`).bind(...params, limit, offset).all(),
    ]);
    return jsonResponse({ items: res.results || [], total: Number(totalRow?.cnt || 0), limit, offset }, 200, request, env);
  }

  if (url.pathname === "/v1/reviews") {
    const limit = Math.min(500, Math.max(1, Number(url.searchParams.get("limit") || 100)));
    const offset = Math.max(0, Number(url.searchParams.get("offset") || 0));
    const lane = (url.searchParams.get("lane") || "").trim();
    const verdict = (url.searchParams.get("verdict") || "").trim();
    const where = [];
    const params = [];
    if (lane) { where.push("lane = ?"); params.push(lane); }
    if (verdict) { where.push("verdict = ?"); params.push(verdict); }
    const whereSql = where.length ? `WHERE ${where.join(" AND ")}` : "";
    const [totalRow, res] = await Promise.all([
      db.prepare(`SELECT COUNT(*) AS cnt FROM reviews ${whereSql}`).bind(...params).first(),
      db.prepare(`SELECT * FROM reviews ${whereSql} ORDER BY rank_score DESC LIMIT ? OFFSET ?`).bind(...params, limit, offset).all(),
    ]);
    return jsonResponse({ items: res.results || [], total: Number(totalRow?.cnt || 0), limit, offset }, 200, request, env);
  }

  if (url.pathname === "/v1/shortlist") {
    const limit = Math.min(500, Math.max(1, Number(url.searchParams.get("limit") || 100)));
    const offset = Math.max(0, Number(url.searchParams.get("offset") || 0));
    const lane = (url.searchParams.get("lane") || "").trim();
    const [totalRow, res] = lane
      ? await Promise.all([
          db.prepare("SELECT COUNT(*) AS cnt FROM shortlist WHERE lane = ?").bind(lane).first(),
          db.prepare("SELECT * FROM shortlist WHERE lane = ? ORDER BY rank ASC LIMIT ? OFFSET ?").bind(lane, limit, offset).all(),
        ])
      : await Promise.all([
          db.prepare("SELECT COUNT(*) AS cnt FROM shortlist").first(),
          db.prepare("SELECT * FROM shortlist ORDER BY lane ASC, rank ASC LIMIT ? OFFSET ?").bind(limit, offset).all(),
        ]);
    return jsonResponse({ items: res.results || [], total: Number(totalRow?.cnt || 0), limit, offset }, 200, request, env);
  }

  if (url.pathname.startsWith("/v1/threads/") && url.pathname.endsWith("/archive")) {
    const tid = decodeURIComponent(url.pathname.slice("/v1/threads/".length, -"/archive".length));
    const [card, versions, review, shortlistRows, pins] = await Promise.all([
      db.prepare("SELECT * FROM cards WHERE thread_id = ?").bind(tid).first().catch(() => null),
      db.prepare("SELECT * FROM card_versions WHERE thread_id = ? ORDER BY is_latest DESC, version_key DESC").bind(tid).all().catch(() => ({ results: [] })),
      db.prepare("SELECT * FROM reviews WHERE thread_id = ?").bind(tid).first().catch(() => null),
      db.prepare("SELECT * FROM shortlist WHERE thread_id = ? ORDER BY lane ASC, rank ASC").bind(tid).all().catch(() => ({ results: [] })),
      db.prepare("SELECT * FROM thread_pins WHERE thread_id = ? ORDER BY ts_ms ASC").bind(tid).all().catch(() => ({ results: [] })),
    ]);
    return jsonResponse({
      thread_id: tid,
      card: card || null,
      card_versions: versions.results || [],
      review: review || null,
      shortlist: shortlistRows.results || [],
      pins: pins.results || [],
    }, 200, request, env);
  }

  return null;
}

export default {
  async fetch(request, env) {
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: corsHeaders(request, env) });
    }

    const url = new URL(request.url);
    const isApi = url.pathname.startsWith("/v1/");

    if (url.pathname === "/v1/health" && request.method === "GET") {
      const [row, cardRow, revRow, slRow, pinRow] = await Promise.all([
        env.DB.prepare("SELECT COUNT(*) AS cnt FROM threads").first(),
        env.DB.prepare("SELECT COUNT(*) AS cnt FROM cards").first().catch(() => ({ cnt: 0 })),
        env.DB.prepare("SELECT COUNT(*) AS cnt FROM reviews").first().catch(() => ({ cnt: 0 })),
        env.DB.prepare("SELECT COUNT(*) AS cnt FROM shortlist").first().catch(() => ({ cnt: 0 })),
        env.DB.prepare("SELECT COUNT(*) AS cnt FROM thread_pins").first().catch(() => ({ cnt: 0 })),
      ]);
      return jsonResponse({
        status: "ok",
        adapter: "d1",
        r2_enabled: Boolean(env.COVERS),
        thread_count: Number(row?.cnt || 0),
        card_count: Number(cardRow?.cnt || 0),
        review_count: Number(revRow?.cnt || 0),
        shortlist_count: Number(slRow?.cnt || 0),
        pin_count: Number(pinRow?.cnt || 0),
      }, 200, request, env);
    }

    // Fail-closed authentication on ALL /v1/* routes AND static assets when AUTH_MODE === "cf_access"
    const principal = await authenticate(request, env);
    if (!principal) {
      if (isApi) return jsonResponse({ detail: "Unauthorized" }, 401, request, env);
      if ((env.AUTH_MODE || "cf_access") === "cf_access") {
        const hint = env.CF_ACCESS_TEAM_DOMAIN && env.CF_ACCESS_AUD
          ? "需要通过 Cloudflare Access 验证身份后访问。"
          : "站点已启用严格私有保护（fail-closed）：等待完成 Cloudflare Access Team Domain 与 AUD 绑定。";
        return new Response(
          `<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>访问受限</title><body style="background:#18191c;color:#e5e7eb;font-family:system-ui,sans-serif;display:grid;place-items:center;min-height:100vh;margin:0;padding:24px"><main style="max-width:440px;background:#2b2d31;padding:28px;border-radius:16px;border:1px solid #3f4147"><h1 style="margin:0 0 12px;font-size:20px">受保护的私有索引站</h1><p style="margin:0;color:#b5bac1;line-height:1.6">${hint}</p></main></body></html>`,
          { status: 401, headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" } },
        );
      }
    }

    if (!isApi && env.ASSETS) return env.ASSETS.fetch(request);

    if (url.pathname === "/v1/auth/me" && request.method === "GET") {
      return jsonResponse(principal, 200, request, env);
    }

    const runtimeCfg = await loadSyncConfig(env);

    if (url.pathname === "/v1/meta/config" && request.method === "GET") {
      const s = runtimeCfg.settings;
      const features = {
        r2_enabled: Boolean(env.COVERS),
        archive_enabled: true,
      };
      if (isAdmin(principal)) {
        features.sync_enabled = runtimeCfg.enabled;
        features.sync_token_configured = runtimeCfg.token_configured;
        features.alert_webhook_configured = runtimeCfg.alert_webhook_configured;
        features.heartbeat_configured = runtimeCfg.heartbeat_configured;
      }
      return jsonResponse({
        site_title: s.site_title,
        auth_mode: env.AUTH_MODE || "cf_access",
        adapter: "d1",
        default_sort_method: s.default_sort_method,
        default_page_size: s.default_page_size,
        default_exemption_markers: s.default_exemption_markers,
        ranking: {
          ucb_strength_weight: s.ucb_strength_weight,
          ucb_exploration_factor: s.ucb_exploration_factor,
          ucb_pool_size: s.ucb_pool_size,
        },
        channel_mappings: s.channel_mappings,
        features,
      }, 200, request, env);
    }

    if (url.pathname === "/v1/meta/guilds" && request.method === "GET") {
      await ensureMirrorSchema(env.DB);
      const gRes = await env.DB.prepare("SELECT * FROM guilds ORDER BY name ASC, guild_id ASC").all().catch(() => ({ results: [] }));
      return jsonResponse(gRes.results || [], 200, request, env);
    }

    if (url.pathname === "/v1/meta/channels" && request.method === "GET") {
      await ensureMirrorSchema(env.DB);
      const gid = (url.searchParams.get("guild_id") || "").trim();
      const includeUnlisted = url.searchParams.get("include_unlisted") === "1" && isAdmin(principal);
      const wlSet = new Set(runtimeCfg.channel_ids || []);
      const [chRes, cntRes, gRes] = await Promise.all([
        gid
          ? env.DB.prepare("SELECT * FROM channels WHERE guild_id = ? ORDER BY position ASC, name ASC, channel_id ASC").bind(gid).all()
          : env.DB.prepare("SELECT * FROM channels ORDER BY guild_id ASC, position ASC, name ASC, channel_id ASC").all(),
        env.DB.prepare("SELECT channel_id, COUNT(*) AS cnt FROM threads WHERE is_deleted = 0 GROUP BY channel_id").all(),
        env.DB.prepare("SELECT guild_id, name, icon_url FROM guilds").all().catch(() => ({ results: [] })),
      ]);
      const counts = new Map((cntRes.results || []).map((r) => [String(r.channel_id), Number(r.cnt || 0)]));
      const guildMap = new Map((gRes.results || []).map((g) => [String(g.guild_id), g]));
      const channels = (chRes.results || [])
        .filter((r) => !wlSet.size || includeUnlisted || wlSet.has(String(r.channel_id)))
        .map((r) => {
          const cid = String(r.channel_id);
          const gObj = guildMap.get(String(r.guild_id || ""));
          return {
            channel_id: cid,
            guild_id: String(r.guild_id || ""),
            guild_name: String(r.guild_name || gObj?.name || ""),
            guild_icon_url: gObj?.icon_url || null,
            name: String(r.name || ""),
            kind: String(r.kind || "forum"),
            parent_id: r.parent_id || null,
            category_name: String(r.category_name || ""),
            position: Number(r.position || 0),
            is_whitelisted: wlSet.size ? wlSet.has(cid) : Boolean(r.is_whitelisted),
            available_tags: safeJsonParse(r.available_tags_json, []),
            thread_count: counts.get(cid) || 0,
            archive_before_ts: r.archive_before_ts || null,
            last_discovered_at: r.last_discovered_at || null,
            last_reconciled_at: r.last_reconciled_at || null,
          };
        });
      return jsonResponse(channels, 200, request, env);
    }

    if (url.pathname === "/v1/meta/tags" && request.method === "GET") {
      const limit = Math.min(1000, Math.max(1, Number(url.searchParams.get("limit") || 200)));
      const cid = (url.searchParams.get("channel_id") || "").trim();
      const res = cid
        ? await env.DB.prepare(
            "SELECT tt.tag_name AS name, COUNT(*) AS thread_count FROM thread_tags tt JOIN threads t ON t.thread_id = tt.thread_id WHERE t.channel_id = ? AND t.is_deleted = 0 GROUP BY tt.tag_name ORDER BY thread_count DESC LIMIT ?",
          ).bind(cid, limit).all()
        : await env.DB.prepare(
            "SELECT tt.tag_name AS name, COUNT(*) AS thread_count FROM thread_tags tt JOIN threads t ON t.thread_id = tt.thread_id WHERE t.is_deleted = 0 GROUP BY tt.tag_name ORDER BY thread_count DESC LIMIT ?",
          ).bind(limit).all();
      return jsonResponse({ tags: res.results || [] }, 200, request, env);
    }

    // Admin-only sync, monitoring, alerting & moderation endpoints (strict fail-closed RBAC)
    if (url.pathname === "/v1/sync/config" && (request.method === "GET" || request.method === "PUT")) {
      if (!isAdmin(principal)) return jsonResponse({ detail: "Admin privilege required" }, 403, request, env);
      if (request.method === "GET") return jsonResponse(runtimeCfg, 200, request, env);
      const body = await request.json();
      return jsonResponse(await saveSyncConfig(env, body), 200, request, env);
    }

    if (url.pathname === "/v1/sync/trigger" && request.method === "POST") {
      if (!isAdmin(principal)) return jsonResponse({ detail: "Admin privilege required" }, 403, request, env);
      const force = url.searchParams.get("force") !== "0";
      return jsonResponse(await runScheduledIndexSync(env, { force }), 200, request, env);
    }

    if (url.pathname === "/v1/sync/mirror/coverage-check" && request.method === "POST") {
      if (!isAdmin(principal)) return jsonResponse({ detail: "Admin privilege required" }, 403, request, env);
      return jsonResponse(await handleMirrorCoverageCheck(env, await request.json()), 200, request, env);
    }

    if (url.pathname === "/v1/sync/mirror/pull" && request.method === "POST") {
      if (!isAdmin(principal)) return jsonResponse({ detail: "Admin privilege required" }, 403, request, env);
      return jsonResponse(await handleMirrorPull(env, await request.json()), 200, request, env);
    }

    if (url.pathname === "/v1/sync/mirror/push" && request.method === "POST") {
      if (!isAdmin(principal)) return jsonResponse({ detail: "Admin privilege required" }, 403, request, env);
      return jsonResponse(await handleMirrorPush(env, await request.json(), 5000), 200, request, env);
    }

    if (url.pathname === "/v1/sync/tasks/claim" && request.method === "POST") {
      if (!isAdmin(principal)) return jsonResponse({ detail: "Admin privilege required" }, 403, request, env);
      return jsonResponse(await handleTasksClaim(env, await request.json()), 200, request, env);
    }

    if (url.pathname === "/v1/sync/tasks/ack" && request.method === "POST") {
      if (!isAdmin(principal)) return jsonResponse({ detail: "Admin privilege required" }, 403, request, env);
      return jsonResponse(await handleTasksAck(env, await request.json()), 200, request, env);
    }

    if (url.pathname === "/v1/admin/channels/sync" && request.method === "POST") {
      if (!isAdmin(principal)) return jsonResponse({ detail: "Admin privilege required" }, 403, request, env);
      const token = String(env.DISCORD_TOKEN || env.DISCORD_BOT_TOKEN || "").trim();
      if (!token) return jsonResponse({ detail: "DISCORD_TOKEN not configured" }, 400, request, env);
      const authHeader = runtimeCfg.auth_prefix ? `${runtimeCfg.auth_prefix} ${token}` : token;
      const out = await syncGuildChannelsFromDiscord(env, runtimeCfg.guild_ids, runtimeCfg.channel_ids, {
        apiBase: runtimeCfg.settings.api_base,
        headers: { Authorization: authHeader, "User-Agent": runtimeCfg.settings.user_agent },
      });
      return jsonResponse(out, 200, request, env);
    }

    if (url.pathname === "/v1/admin/record-types" && request.method === "GET") {
      if (!isAdmin(principal)) return jsonResponse({ detail: "Admin privilege required" }, 403, request, env);
      await ensureMirrorSchema(env.DB);
      const rows = await env.DB.prepare("SELECT * FROM record_types ORDER BY category ASC, code ASC").all().catch(() => ({ results: [] }));
      return jsonResponse({ items: rows.results || [] }, 200, request, env);
    }

    if (url.pathname === "/v1/admin/crawl-events" && request.method === "GET") {
      if (!isAdmin(principal)) return jsonResponse({ detail: "Admin privilege required" }, 403, request, env);
      await ensureMirrorSchema(env.DB);
      const limit = Math.max(1, Math.min(200, Number(url.searchParams.get("limit") || 50)));
      const typeCode = (url.searchParams.get("type_code") || "").trim();
      const rows = typeCode
        ? await env.DB.prepare("SELECT * FROM crawl_events_summary WHERE type_code = ? ORDER BY ts_iso DESC LIMIT ?").bind(typeCode, limit).all().catch(() => ({ results: [] }))
        : await env.DB.prepare("SELECT * FROM crawl_events_summary ORDER BY ts_iso DESC LIMIT ?").bind(limit).all().catch(() => ({ results: [] }));
      return jsonResponse({ items: rows.results || [] }, 200, request, env);
    }

    if (url.pathname === "/v1/admin/status" && request.method === "GET") {
      if (!isAdmin(principal)) return jsonResponse({ detail: "Admin privilege required" }, 403, request, env);
      const [tRow, aRow, pRow] = await Promise.all([
        env.DB.prepare("SELECT COUNT(*) AS cnt FROM threads WHERE is_deleted = 0").first().catch(() => ({ cnt: 0 })),
        env.DB.prepare("SELECT COUNT(*) AS cnt FROM authors").first().catch(() => ({ cnt: 0 })),
        env.DB.prepare("SELECT COUNT(*) AS cnt FROM banner_items WHERE status = 'pending'").first().catch(() => ({ cnt: 0 })),
      ]);
      const alertState = runtimeCfg.last_result?.alert_state || {};
      const staleHours = Math.max(1, Number(runtimeCfg.settings.stale_alert_hours || 14));
      const lastSuccessMs = alertState.last_success_at ? Date.parse(alertState.last_success_at) : 0;
      const stale = Boolean(lastSuccessMs > 0 && (Date.now() - lastSuccessMs) > staleHours * 3600 * 1000);
      return jsonResponse({
        healthy: !alertState.is_failing && !stale,
        stale,
        consecutive_failures: Number(alertState.consecutive_failures || 0),
        last_success_at: alertState.last_success_at || null,
        last_run_at: runtimeCfg.last_run_at,
        next_run_after_ms: runtimeCfg.next_run_after_ms,
        last_error_summary: alertState.last_error_summary || "",
        token_configured: runtimeCfg.token_configured,
        alert_webhook_configured: runtimeCfg.alert_webhook_configured,
        heartbeat_configured: runtimeCfg.heartbeat_configured,
        progress: runtimeCfg.progress || null,
        counts: {
          threads: Number(tRow?.cnt || 0),
          authors: Number(aRow?.cnt || 0),
          pending_banners: Number(pRow?.cnt || 0),
        },
        last_result: runtimeCfg.last_result || {},
      }, 200, request, env);
    }

    if (url.pathname === "/v1/admin/alert/test" && request.method === "POST") {
      if (!isAdmin(principal)) return jsonResponse({ detail: "Admin privilege required" }, 403, request, env);
      const outcome = await sendAlertWebhook(env, {
        severity: "ok",
        title: "Odysseia 测试告警通知",
        message: `管理员 ${principal.display_name || principal.subject} 发起的测试通知，链路正常。`,
        meta: { source: "manual_test" },
      });
      return jsonResponse(outcome, outcome.sent ? 200 : 502, request, env);
    }

    if (url.pathname === "/v1/admin/banners" && request.method === "GET") {
      if (!isAdmin(principal)) return jsonResponse({ detail: "Admin privilege required" }, 403, request, env);
      const stFilter = (url.searchParams.get("status") || "").trim();
      const res = stFilter
        ? await env.DB.prepare("SELECT * FROM banner_items WHERE status = ? ORDER BY created_at DESC").bind(stFilter).all()
        : await env.DB.prepare("SELECT * FROM banner_items ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, created_at DESC").all();
      return jsonResponse({ items: res.results || [] }, 200, request, env);
    }

    if (url.pathname.startsWith("/v1/admin/banners/") && (request.method === "PATCH" || request.method === "DELETE")) {
      if (!isAdmin(principal)) return jsonResponse({ detail: "Admin privilege required" }, 403, request, env);
      const bid = decodeURIComponent(url.pathname.slice("/v1/admin/banners/".length));
      if (request.method === "DELETE") {
        await env.DB.prepare("DELETE FROM banner_items WHERE banner_id = ?").bind(bid).run();
        return jsonResponse({ ok: true, banner_id: bid }, 200, request, env);
      }
      const body = await request.json();
      const nextStatus = ["approved", "rejected", "pending"].includes(body.status) ? body.status : null;
      if (!nextStatus) return jsonResponse({ detail: "invalid status" }, 400, request, env);
      await env.DB.prepare("UPDATE banner_items SET status = ? WHERE banner_id = ?").bind(nextStatus, bid).run();
      const updated = await env.DB.prepare("SELECT * FROM banner_items WHERE banner_id = ?").bind(bid).first();
      if (!updated) return jsonResponse({ detail: "Not found" }, 404, request, env);
      return jsonResponse(updated, 200, request, env);
    }

    if (url.pathname === "/v1/search" && request.method === "POST") {
      return handleSearch(request, env, runtimeCfg, principal);
    }

    const archiveRes = await handleArchiveRoutes(url, request, env);
    if (archiveRes) return archiveRes;

    if (url.pathname.startsWith("/v1/threads/") && request.method === "GET") {
      const tid = decodeURIComponent(url.pathname.slice("/v1/threads/".length));
      const row = await env.DB.prepare(
        `SELECT t.thread_id, t.guild_id, t.channel_id, t.author_id, t.title, t.first_message_content,
                t.first_message_excerpt, t.created_at, t.last_active_at, t.reaction_count, t.reply_count,
                t.display_count, t.collection_count, t.thumbnail_urls_json, t.cover_key, t.has_card,
                t.card_meta_json, t.is_rebuild, t.rebuild_status, t.is_deleted,
                a.name AS a_name, a.global_name AS a_global_name, a.display_name AS a_display_name, a.avatar_url AS a_avatar_url
         FROM threads t LEFT JOIN authors a ON a.author_id = t.author_id WHERE t.thread_id = ?`,
      ).bind(tid).first();
      if (!row) return jsonResponse({ detail: "Thread not found" }, 404, request, env);
      const trows = await env.DB.prepare("SELECT tag_name FROM thread_tags WHERE thread_id = ? ORDER BY tag_name ASC").bind(tid).all();
      return jsonResponse({
        ...formatThreadSummary(row, (trows.results || []).map((t) => String(t.tag_name))),
        first_message_content: String(row.first_message_content || row.first_message_excerpt || ""),
        collection_count: Number(row.collection_count || 0),
        card_meta: safeJsonParse(row.card_meta_json, {}),
      }, 200, request, env);
    }

    if (url.pathname === "/v1/media/refresh" && request.method === "POST") {
      const body = await request.json();
      const now = Date.now();
      const cooldownMs = runtimeCfg.settings.refresh_cooldown_s * 1000;
      const batchLimit = runtimeCfg.settings.refresh_batch_limit;
      const results = [];
      for (const item of (body.items || []).slice(0, batchLimit)) {
        const tid = String(item.thread_id || "");
        const prev = refreshCooldown.get(tid) || 0;
        if (prev && now - prev < cooldownMs) {
          results.push({ thread_id: tid, status: "cooldown", thumbnail_urls: [] });
          continue;
        }
        refreshCooldown.set(tid, now);
        const row = await env.DB.prepare("SELECT thumbnail_urls_json FROM threads WHERE thread_id = ?").bind(tid).first();
        results.push({
          thread_id: tid,
          status: row ? "cached" : "not_found",
          thumbnail_urls: row ? safeJsonParse(row.thumbnail_urls_json, []) : [],
        });
      }
      return jsonResponse({ results }, 200, request, env);
    }

    if (url.pathname.startsWith("/v1/media/") && request.method === "GET") {
      if (!env.COVERS) return jsonResponse({ detail: "R2 cover cache not enabled" }, 404, request, env);
      const key = decodeURIComponent(url.pathname.slice("/v1/media/".length));
      const obj = await env.COVERS.get(key);
      if (!obj) return jsonResponse({ detail: "Cover not found" }, 404, request, env);
      const h = corsHeaders(request, env);
      h.set("Content-Type", obj.httpMetadata?.contentType || "image/webp");
      h.set("Cache-Control", "private, max-age=86400");
      return new Response(obj.body, { status: 200, headers: h });
    }

    const personalRes = await handlePersonalRoutes(url, request, env, principal, runtimeCfg);
    if (personalRes) return personalRes;

    return jsonResponse({ detail: "Not found" }, 404, request, env);
  },
  async scheduled(_event, env, ctx) {
    ctx.waitUntil(runScheduledIndexSync(env));
  },
};
