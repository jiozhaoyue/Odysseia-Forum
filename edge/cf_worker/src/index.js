/**
 * Odysseia Indexer Edge Worker — implements contracts/api.openapi.json v2.0.0.
 * - Full RS256 JWKS verification for Cloudflare Access (fail-closed)
 * - Same-origin Static Assets hosting + /v1/* API (zero CORS exposure)
 * - Bounded D1 FTS5 + Intl.Segmenter('zh-CN') search (no full-table scan, no N+1)
 * - Full personal/community API (booklists, collections, follows, preferences, banners, export/import)
 * - Optional R2 cover serving
 */

const memoryRoleCache = new Map();
const refreshCooldown = new Map();
const jwksCache = new Map(); // url -> { keys: Map<kid, CryptoKey>, expiresAt: number }

const COLLECTION_TYPE_THREAD = 1;
const COLLECTION_TYPE_BOOKLIST = 2;
const BACKUP_FORMAT = "odysseia-backup-v2";
const COMPATIBLE_FORMATS = ["odysseia-backup-v2", "odysseia-forum-v1", "odysseia-crawler-v2"];

function corsHeaders(request, env) {
  const reqOrigin = request.headers.get("Origin") || "";
  const allowed = String(env.FRONTEND_ORIGIN || "").trim();
  const h = new Headers({
    "Access-Control-Allow-Methods": "GET, POST, PUT, PATCH, DELETE, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Authorization, X-API-Key, CF-Access-Jwt-Assertion",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
  });
  if (allowed && allowed !== "*" && reqOrigin === allowed) {
    h.set("Access-Control-Allow-Origin", allowed);
    h.set("Access-Control-Allow-Credentials", "true");
    h.set("Vary", "Origin");
  }
  return h;
}

function jsonResponse(payload, status, request, env) {
  const h = corsHeaders(request, env);
  h.set("Content-Type", "application/json; charset=utf-8");
  return new Response(JSON.stringify(payload), { status, headers: h });
}

function nowIso() {
  return new Date().toISOString();
}

function safeJsonParse(raw, fallback) {
  if (!raw) return fallback;
  if (typeof raw !== "string") return raw;
  try {
    return JSON.parse(raw);
  } catch {
    return fallback;
  }
}

function b64urlToBytes(str) {
  const pad = "=".repeat((4 - (str.length % 4)) % 4);
  const bin = atob(str.replace(/-/g, "+").replace(/_/g, "/") + pad);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
  return bytes;
}

function b64urlToJson(str) {
  return JSON.parse(new TextDecoder().decode(b64urlToBytes(str)));
}

function timingSafeEqual(a, b) {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i += 1) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

function getCookie(request, name) {
  const cookie = request.headers.get("Cookie") || "";
  for (const part of cookie.split(";")) {
    const idx = part.indexOf("=");
    if (idx === -1) continue;
    const k = part.slice(0, idx).trim();
    if (k === name) return part.slice(idx + 1).trim();
  }
  return "";
}

function normalizeTeamDomain(raw) {
  const val = String(raw || "").trim().replace(/\/+$/, "");
  if (!val) return "";
  return val.startsWith("https://") ? val : `https://${val}`;
}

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
        ["verify"]
      );
      keys.set(String(jwk.kid), cryptoKey);
    }
    entry = { keys, expiresAt: now + 10 * 60 * 1000 };
    jwksCache.set(certsUrl, entry);
  }
  if (kid) return entry.keys.get(String(kid)) || null;
  return null;
}

async function verifyCfAccessJwt(token, env) {
  const parts = token.split(".");
  if (parts.length !== 3) return null;
  const teamDomain = normalizeTeamDomain(env.CF_ACCESS_TEAM_DOMAIN);
  const expectedAud = String(env.CF_ACCESS_AUD || "").trim();
  if (!teamDomain || !expectedAud) {
    // Fail-closed: never accept unverified JWT assertions in production.
    return null;
  }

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
    enc.encode(`${parts[0]}.${parts[1]}`)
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
  const allowedEmails = String(env.ALLOWED_EMAILS || "")
    .split(",")
    .map((s) => s.trim().toLowerCase())
    .filter(Boolean);
  if (allowedEmails.length > 0 && (!email || !allowedEmails.includes(email))) {
    return null;
  }

  const subject = String(payload.sub || email || "");
  if (!subject) return null;
  return { subject, provider: "cf_access", display_name: email || subject, roles: [] };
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
    ["verify"]
  );
  const valid = await crypto.subtle.verify(
    "HMAC",
    key,
    b64urlToBytes(parts[2]),
    enc.encode(`${parts[0]}.${parts[1]}`)
  );
  if (!valid) return null;
  const payload = b64urlToJson(parts[1]);
  if (!payload.exp || payload.exp <= Math.floor(Date.now() / 1000)) return null;
  return payload;
}

async function hasDiscordRoleCached(env, userId) {
  if (!env.BOT_TOKEN || !env.GUILD_ID || !env.ROLE_IDS) return true;
  const ttlS = Number(env.DISCORD_ROLE_CACHE_TTL_S || 21600);
  const cacheKey = `role:${env.GUILD_ID}:${userId}`;
  if (env.ROLE_CACHE) {
    const cached = await env.ROLE_CACHE.get(cacheKey);
    if (cached === "1") return true;
    if (cached === "0") return false;
  } else {
    const hit = memoryRoleCache.get(cacheKey);
    if (hit && hit.exp > Date.now()) return hit.ok;
  }
  const res = await fetch(`https://discord.com/api/v10/guilds/${env.GUILD_ID}/members/${userId}`, {
    headers: { Authorization: `Bot ${env.BOT_TOKEN}` },
  });
  let ok = false;
  if (res.ok) {
    const member = await res.json();
    const allowed = new Set(String(env.ROLE_IDS).split(",").map((s) => s.trim()).filter(Boolean));
    ok = Array.isArray(member.roles) && member.roles.some((r) => allowed.has(r));
  }
  const effectiveTtl = ok ? ttlS : 300;
  if (env.ROLE_CACHE) {
    await env.ROLE_CACHE.put(cacheKey, ok ? "1" : "0", { expirationTtl: effectiveTtl });
  } else {
    memoryRoleCache.set(cacheKey, { ok, exp: Date.now() + effectiveTtl * 1000 });
  }
  return ok;
}

async function authenticate(request, env) {
  const mode = env.AUTH_MODE || "cf_access";

  if (mode === "cf_access") {
    const assertion = request.headers.get("CF-Access-Jwt-Assertion") || getCookie(request, "CF_Authorization");
    if (!assertion) return null;
    return verifyCfAccessJwt(assertion, env);
  }

  if (mode === "api_token") {
    const expected = String(env.API_TOKEN || "").trim();
    if (!expected) return null;
    const auth = request.headers.get("Authorization") || "";
    const candidate = (auth.toLowerCase().startsWith("bearer ") ? auth.slice(7).trim() : "")
      || (request.headers.get("X-API-Key") || "").trim()
      || getCookie(request, "ody_token").trim();
    if (!candidate || !timingSafeEqual(candidate, expected)) return null;
    return { subject: "owner", provider: "api_token", display_name: "Owner", roles: [] };
  }

  if (mode === "discord_oauth_cached") {
    const auth = request.headers.get("Authorization") || "";
    const token = (auth.toLowerCase().startsWith("bearer ") ? auth.slice(7).trim() : "")
      || getCookie(request, "session").trim();
    if (!token) return null;
    const payload = await verifyHs256Jwt(token, env.JWT_SECRET);
    if (!payload) return null;
    const uid = String(payload.id || payload.sub || "");
    if (!uid || !(await hasDiscordRoleCached(env, uid))) return null;
    return { subject: uid, provider: "discord_oauth_cached", display_name: String(payload.username || uid), roles: [] };
  }

  return null;
}

function tokenizeQuery(text) {
  if (!text) return [];
  const lower = String(text).toLowerCase().trim();
  const out = [];
  const seen = new Set();
  if (typeof Intl !== "undefined" && Intl.Segmenter) {
    const seg = new Intl.Segmenter("zh-CN", { granularity: "word" });
    for (const part of seg.segment(lower)) {
      if (part.isWordLike) {
        const tok = part.segment.trim();
        if (tok && !seen.has(tok)) {
          seen.add(tok);
          out.push(tok);
        }
      }
    }
  } else {
    for (const tok of lower.split(/\s+/)) {
      if (tok && !seen.has(tok)) {
        seen.add(tok);
        out.push(tok);
      }
    }
  }
  return out;
}

function ftsQuote(tok) {
  return `"${tok.replace(/"/g, '""')}"`;
}

function parseKeywordsDsl(raw) {
  const tokens = [];
  let authorName = null;
  if (!raw) return { terms: [], authorName: null };
  for (const part of String(raw).trim().split(/\s+/)) {
    if (part.toLowerCase().startsWith("author:")) {
      authorName = part.slice(7).trim() || null;
    } else if (part) {
      tokens.push(part);
    }
  }
  return { terms: tokens, authorName };
}

function parseIntRange(raw) {
  if (!raw) return [null, null];
  const m = String(raw).trim().match(/^([\[(])\s*(\d*)\s*,\s*(\d*)\s*([\])])$/);
  if (!m) return [null, null];
  const minVal = m[2] ? Number(m[2]) + (m[1] === "(" ? 1 : 0) : null;
  const maxVal = m[3] ? Number(m[3]) - (m[4] === ")" ? 1 : 0) : null;
  return [minVal, maxVal];
}

function computeUcb1(reaction, display, totalDisplay, w = 1.0, c = 1.0) {
  const x = Math.max(0, Number(reaction || 0));
  const n = Number(display || 0) > 0 ? Number(display) : 1.0;
  const bigN = Math.max(1, Number(totalDisplay || 1));
  return w * (x / n) + c * Math.sqrt(Math.log(bigN) / n);
}

function formatThreadSummary(r, tags) {
  return {
    thread_id: String(r.thread_id),
    guild_id: String(r.guild_id || ""),
    channel_id: String(r.channel_id || ""),
    title: String(r.title || ""),
    author: r.author_id
      ? {
          author_id: String(r.author_id),
          name: String(r.a_name || ""),
          global_name: r.a_global_name || null,
          display_name: String(r.a_display_name || ""),
          avatar_url: r.a_avatar_url || null,
        }
      : null,
    created_at: r.created_at,
    last_active_at: r.last_active_at,
    reaction_count: Number(r.reaction_count || 0),
    reply_count: Number(r.reply_count || 0),
    display_count: Number(r.display_count || 0),
    first_message_excerpt: String(r.first_message_excerpt || ""),
    thumbnail_urls: safeJsonParse(r.thumbnail_urls_json, []),
    cover_key: r.cover_key || null,
    tags: tags || [],
    virtual_tags: [],
    has_card: Boolean(r.has_card),
    is_rebuild: Boolean(r.is_rebuild),
    rebuild_status: String(r.rebuild_status || "normal"),
    is_deleted: Boolean(r.is_deleted),
  };
}

async function fetchTagsByThreadIds(db, threadIds) {
  const map = new Map();
  if (!threadIds.length) return map;
  const ph = threadIds.map(() => "?").join(",");
  const res = await db.prepare(
    `SELECT thread_id, tag_name FROM thread_tags WHERE thread_id IN (${ph}) ORDER BY tag_name ASC`
  ).bind(...threadIds).all();
  for (const row of res.results || []) {
    const tid = String(row.thread_id);
    if (!map.has(tid)) map.set(tid, []);
    map.get(tid).push(String(row.tag_name));
  }
  return map;
}

async function handleSearch(request, env) {
  const q = await request.json();
  const limit = Math.min(100, Math.max(1, Number(q.limit || 24)));
  const offset = Math.max(0, Number(q.offset || 0));
  const where = [];
  const params = [];

  if (!q.include_deleted) where.push("t.is_deleted = 0");
  if (q.guild_id) {
    where.push("t.guild_id = ?");
    params.push(String(q.guild_id));
  }
  if (Array.isArray(q.channel_ids) && q.channel_ids.length) {
    where.push(`t.channel_id IN (${q.channel_ids.map(() => "?").join(",")})`);
    params.push(...q.channel_ids.map(String));
  }
  if (Array.isArray(q.exclude_thread_ids) && q.exclude_thread_ids.length) {
    where.push(`t.thread_id NOT IN (${q.exclude_thread_ids.map(() => "?").join(",")})`);
    params.push(...q.exclude_thread_ids.map(String));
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

  if (q.created_after) {
    where.push("t.created_at >= ?");
    params.push(String(q.created_after));
  }
  if (q.created_before) {
    where.push("t.created_at <= ?");
    params.push(`${String(q.created_before).slice(0, 10)}T23:59:59+99:99`);
  }
  if (q.active_after) {
    where.push("t.last_active_at >= ?");
    params.push(String(q.active_after));
  }
  if (q.active_before) {
    where.push("t.last_active_at <= ?");
    params.push(`${String(q.active_before).slice(0, 10)}T23:59:59+99:99`);
  }

  const [rMin, rMax] = parseIntRange(q.reaction_count_range);
  if (rMin !== null) {
    where.push("t.reaction_count >= ?");
    params.push(rMin);
  }
  if (rMax !== null && rMax < 9999999) {
    where.push("t.reaction_count <= ?");
    params.push(rMax);
  }
  const [rpMin, rpMax] = parseIntRange(q.reply_count_range);
  if (rpMin !== null) {
    where.push("t.reply_count >= ?");
    params.push(rpMin);
  }
  if (rpMax !== null && rpMax < 9999999) {
    where.push("t.reply_count <= ?");
    params.push(rpMax);
  }

  if (Array.isArray(q.include_tags) && q.include_tags.length) {
    const ph = q.include_tags.map(() => "?").join(",");
    if (q.tag_logic === "or") {
      where.push(`EXISTS (SELECT 1 FROM thread_tags tt WHERE tt.thread_id = t.thread_id AND tt.tag_name IN (${ph}))`);
      params.push(...q.include_tags);
    } else {
      where.push(`(SELECT COUNT(DISTINCT tt.tag_name) FROM thread_tags tt WHERE tt.thread_id = t.thread_id AND tt.tag_name IN (${ph})) = ?`);
      params.push(...q.include_tags, new Set(q.include_tags).size);
    }
  }
  if (Array.isArray(q.exclude_tags) && q.exclude_tags.length) {
    const ph = q.exclude_tags.map(() => "?").join(",");
    where.push(`NOT EXISTS (SELECT 1 FROM thread_tags tt WHERE tt.thread_id = t.thread_id AND tt.tag_name IN (${ph}))`);
    params.push(...q.exclude_tags);
  }

  const dsl = parseKeywordsDsl(q.keywords);
  const effectiveAuthor = q.author_name || dsl.authorName;
  if (effectiveAuthor) {
    const like = `%${String(effectiveAuthor).toLowerCase()}%`;
    where.push("(LOWER(COALESCE(a.name,'')) LIKE ? OR LOWER(COALESCE(a.display_name,'')) LIKE ? OR LOWER(COALESCE(a.global_name,'')) LIKE ?)");
    params.push(like, like, like);
  }

  if (dsl.terms.length) {
    const toks = tokenizeQuery(dsl.terms.join(" "));
    if (toks.length) {
      where.push("t.rowid IN (SELECT rowid FROM thread_fts WHERE thread_fts MATCH ?)");
      params.push(toks.map(ftsQuote).join(" AND "));
    }
  }

  if (q.exclude_keywords) {
    const exToks = tokenizeQuery(String(q.exclude_keywords));
    if (exToks.length) {
      where.push("t.rowid NOT IN (SELECT rowid FROM thread_fts WHERE thread_fts MATCH ?)");
      params.push(exToks.map(ftsQuote).join(" OR "));
    }
  }

  const whereSql = where.length ? `WHERE ${where.join(" AND ")}` : "";
  const countRow = await env.DB.prepare(
    `SELECT COUNT(*) AS cnt FROM threads t LEFT JOIN authors a ON a.author_id = t.author_id ${whereSql}`
  ).bind(...params).first();
  const total = Number(countRow?.cnt || 0);

  const dir = q.sort_order === "asc" ? "ASC" : "DESC";
  const sortMap = {
    created_at: "t.created_at",
    last_active: "t.last_active_at",
    reaction_count: "t.reaction_count",
    reply_count: "t.reply_count",
    updated_at: "t.updated_at",
  };

  let rows;
  if (!q.sort_method || q.sort_method === "comprehensive") {
    // Bounded candidate window prevents unbounded full-table scans on Workers memory/CPU.
    const poolSize = Math.min(500, Math.max(limit + offset, 120));
    const res = await env.DB.prepare(
      `SELECT t.thread_id, t.guild_id, t.channel_id, t.author_id, t.title, t.created_at, t.last_active_at,
              t.reaction_count, t.reply_count, t.display_count, t.first_message_excerpt,
              t.thumbnail_urls_json, t.cover_key, t.has_card, t.is_rebuild, t.rebuild_status, t.is_deleted,
              a.name AS a_name, a.global_name AS a_global_name, a.display_name AS a_display_name, a.avatar_url AS a_avatar_url
       FROM threads t LEFT JOIN authors a ON a.author_id = t.author_id
       ${whereSql}
       ORDER BY t.reaction_count DESC, t.last_active_at DESC
       LIMIT ?`
    ).bind(...params, poolSize).all();
    const pool = res.results || [];
    const totalDisp = pool.reduce((acc, r) => acc + Math.max(1, Number(r.display_count || 0)), 1);
    const ranked = pool.map((r) => ({ score: computeUcb1(r.reaction_count, r.display_count, totalDisp), row: r }));
    ranked.sort((a, b) => (dir === "DESC" ? b.score - a.score : a.score - b.score));
    rows = ranked.slice(offset, offset + limit).map((x) => x.row);
  } else {
    const orderCol = sortMap[q.sort_method] || "t.last_active_at";
    const res = await env.DB.prepare(
      `SELECT t.thread_id, t.guild_id, t.channel_id, t.author_id, t.title, t.created_at, t.last_active_at,
              t.reaction_count, t.reply_count, t.display_count, t.first_message_excerpt,
              t.thumbnail_urls_json, t.cover_key, t.has_card, t.is_rebuild, t.rebuild_status, t.is_deleted,
              a.name AS a_name, a.global_name AS a_global_name, a.display_name AS a_display_name, a.avatar_url AS a_avatar_url
       FROM threads t LEFT JOIN authors a ON a.author_id = t.author_id
       ${whereSql}
       ORDER BY ${orderCol} ${dir}, t.thread_id DESC
       LIMIT ? OFFSET ?`
    ).bind(...params, limit, offset).all();
    rows = res.results || [];
  }

  const tagMap = await fetchTagsByThreadIds(env.DB, rows.map((r) => String(r.thread_id)));
  const results = rows.map((r) => formatThreadSummary(r, tagMap.get(String(r.thread_id)) || []));

  // Return scoped available tags for the tag cloud (1 cheap query).
  const availSql = Array.isArray(q.channel_ids) && q.channel_ids.length
    ? `SELECT tt.tag_name, COUNT(*) AS cnt FROM thread_tags tt JOIN threads t ON t.thread_id = tt.thread_id WHERE t.is_deleted = 0 AND t.channel_id IN (${q.channel_ids.map(() => "?").join(",")}) GROUP BY tt.tag_name ORDER BY cnt DESC LIMIT 100`
    : "SELECT tt.tag_name, COUNT(*) AS cnt FROM thread_tags tt JOIN threads t ON t.thread_id = tt.thread_id WHERE t.is_deleted = 0 GROUP BY tt.tag_name ORDER BY cnt DESC LIMIT 100";
  const availParams = Array.isArray(q.channel_ids) && q.channel_ids.length ? q.channel_ids.map(String) : [];
  const availRows = await env.DB.prepare(availSql).bind(...availParams).all();
  const available_tags = (availRows.results || []).map((r) => String(r.tag_name));

  return jsonResponse({ total, limit, offset, results, available_tags, virtual_tags: [] }, 200, request, env);
}

// --- Personal & Community Store helpers (mirrors SqlitePersonalStore) ---

function mapBooklistRow(r, collected = false) {
  return {
    id: String(r.booklist_id),
    booklist_id: String(r.booklist_id),
    owner_id: String(r.owner_id),
    title: String(r.title),
    description: r.description || null,
    cover_image_url: r.cover_image_url || null,
    is_public: Boolean(r.is_public),
    display_type: Number(r.display_type || 1),
    item_count: Number(r.item_count || 0),
    collection_count: Number(r.collection_count || 0),
    view_count: Number(r.view_count || 0),
    created_at: String(r.created_at),
    updated_at: String(r.updated_at),
    collected_flag: Boolean(collected),
  };
}

function mapPrefsRow(r, userId, guildId) {
  if (!r) {
    return {
      user_id: userId,
      guild_id: guildId,
      preferred_channels: [],
      include_authors: [],
      exclude_authors: [],
      created_after: null,
      created_before: null,
      active_after: null,
      active_before: null,
      include_tags: [],
      exclude_tags: [],
      include_keywords: "",
      exclude_keywords: "",
      exclude_keyword_exemption_markers: ["禁", "🈲"],
      preview_image_mode: "thumbnail",
      results_per_page: 20,
      sort_method: "comprehensive",
      custom_base_sort: "comprehensive",
    };
  }
  return {
    user_id: String(r.user_id),
    guild_id: String(r.guild_id),
    preferred_channels: safeJsonParse(r.preferred_channels_json, []),
    include_authors: safeJsonParse(r.include_authors_json, []),
    exclude_authors: safeJsonParse(r.exclude_authors_json, []),
    created_after: r.created_after || null,
    created_before: r.created_before || null,
    active_after: r.active_after || null,
    active_before: r.active_before || null,
    include_tags: safeJsonParse(r.include_tags_json, []),
    exclude_tags: safeJsonParse(r.exclude_tags_json, []),
    include_keywords: String(r.include_keywords || ""),
    exclude_keywords: String(r.exclude_keywords || ""),
    exclude_keyword_exemption_markers: safeJsonParse(r.exclude_keyword_exemption_markers_json, ["禁", "🈲"]),
    preview_image_mode: String(r.preview_image_mode || "thumbnail"),
    results_per_page: Number(r.results_per_page || 20),
    sort_method: String(r.sort_method || "comprehensive"),
    custom_base_sort: String(r.custom_base_sort || "comprehensive"),
  };
}

function asStrList(v) {
  if (Array.isArray(v)) return v.map(String).filter(Boolean);
  if (typeof v === "string") {
    const s = v.trim();
    if (!s) return [];
    const parsed = safeJsonParse(s, null);
    if (Array.isArray(parsed)) return parsed.map(String).filter(Boolean);
    return s.split(",").map((x) => x.trim()).filter(Boolean);
  }
  return [];
}

function asIso(v, fallback) {
  if (!v) return fallback;
  if (typeof v === "number") {
    const ms = v > 1e12 ? v : v * 1000;
    return new Date(ms).toISOString();
  }
  return String(v);
}

function normalizeBackup(raw, ownerOverride) {
  const now = nowIso();
  const data = raw && typeof raw.data === "object" && raw.data ? raw.data : (raw || {});
  const out = {
    booklists: [],
    booklist_items: [],
    user_collections: [],
    thread_follows: [],
    user_search_preferences: [],
    user_update_preferences: [],
    banners: [],
  };
  for (const [i, x] of (data.booklists || data.booklist || []).entries()) {
    if (!x || !x.title) continue;
    out.booklists.push({
      booklist_id: String(x.booklist_id || x.id || `imp-bl-${i + 1}`),
      owner_id: ownerOverride || String(x.owner_id || "owner"),
      title: String(x.title).trim(),
      description: x.description || null,
      cover_image_url: x.cover_image_url || null,
      is_public: x.is_public ? 1 : 0,
      display_type: Number(x.display_type || 1),
      item_count: Number(x.item_count || 0),
      collection_count: Number(x.collection_count || 0),
      view_count: Number(x.view_count || 0),
      created_at: asIso(x.created_at || x.synced_ms, now),
      updated_at: asIso(x.updated_at || x.created_at || x.synced_ms, now),
    });
  }
  for (const [i, x] of (data.booklist_items || data.booklist_item || []).entries()) {
    const bid = String(x?.booklist_id || "");
    const tid = String(x?.thread_id || "");
    if (!bid || !tid) continue;
    out.booklist_items.push({
      item_id: String(x.item_id || x.booklist_item_id || x.id || `${bid}:${tid}`),
      booklist_id: bid,
      thread_id: tid,
      comment: x.comment || null,
      display_order: Number(x.display_order ?? x.position ?? i),
      added_at: asIso(x.added_at || x.created_at, now),
    });
  }
  for (const x of (data.user_collections || data.collections || data.user_collection || [])) {
    const tid = String(x?.target_id || x?.thread_id || "");
    if (!tid) continue;
    out.user_collections.push({
      user_id: ownerOverride || String(x.user_id || "owner"),
      target_type: Number(x.target_type || 1) === 2 ? 2 : 1,
      target_id: tid,
      note: x.note || null,
      created_at: asIso(x.created_at, now),
    });
  }
  for (const x of (data.thread_follows || data.follows || data.thread_follow || [])) {
    const tid = String(x?.thread_id || "");
    if (!tid) continue;
    out.thread_follows.push({
      user_id: ownerOverride || String(x.user_id || "owner"),
      thread_id: tid,
      followed_at: asIso(x.followed_at || x.created_at, now),
      last_viewed_at: x.last_viewed_at ? asIso(x.last_viewed_at, now) : null,
    });
  }
  let rawPrefs = data.user_search_preferences || data.preferences || [];
  if (rawPrefs && !Array.isArray(rawPrefs)) rawPrefs = [rawPrefs];
  for (const x of rawPrefs) {
    if (!x || typeof x !== "object") continue;
    out.user_search_preferences.push({
      user_id: ownerOverride || String(x.user_id || "owner"),
      guild_id: String(x.guild_id || "0"),
      preferred_channels: asStrList(x.preferred_channels || x.preferred_channels_json),
      include_authors: asStrList(x.include_authors || x.include_authors_json),
      exclude_authors: asStrList(x.exclude_authors || x.exclude_authors_json),
      created_after: x.created_after || null,
      created_before: x.created_before || null,
      active_after: x.active_after || null,
      active_before: x.active_before || null,
      include_tags: asStrList(x.include_tags || x.include_tags_json),
      exclude_tags: asStrList(x.exclude_tags || x.exclude_tags_json),
      include_keywords: String(x.include_keywords || ""),
      exclude_keywords: String(x.exclude_keywords || ""),
      exclude_keyword_exemption_markers: asStrList(x.exclude_keyword_exemption_markers || ["禁", "🈲"]),
      preview_image_mode: String(x.preview_image_mode || "thumbnail"),
      results_per_page: Math.max(1, Math.min(100, Number(x.results_per_page || 20))),
      sort_method: String(x.sort_method || "comprehensive"),
      custom_base_sort: String(x.custom_base_sort || "comprehensive"),
    });
  }
  for (const x of (data.user_update_preferences || data.user_update_preference || [])) {
    const tid = String(x?.thread_id || "");
    if (!tid) continue;
    out.user_update_preferences.push({
      user_id: ownerOverride || String(x.user_id || "owner"),
      thread_id: tid,
      auto_sync: x.auto_sync ? 1 : 0,
      no_remind: x.no_remind ? 1 : 0,
    });
  }
  for (const [i, x] of (data.banners || data.banner_items || data.banner_carousel || []).entries()) {
    const tid = String(x?.thread_id || "");
    const cover = String(x?.cover_image_url || "").trim();
    if (!tid || !cover) continue;
    out.banners.push({
      banner_id: String(x.banner_id || x.id || `bn-${tid}-${i + 1}`),
      thread_id: tid,
      title: String(x.title || ""),
      cover_image_url: cover,
      target_scope: String(x.target_scope || x.channel_id || "global"),
      applicant_id: ownerOverride || String(x.applicant_id || ""),
      status: String(x.status || "approved"),
      display_order: Number(x.display_order || i),
      created_at: asIso(x.created_at, now),
    });
  }
  return out;
}

async function handlePersonalRoutes(url, request, env, principal) {
  const db = env.DB;
  const uid = String(principal.subject);
  const path = url.pathname;
  const method = request.method;

  // --- Booklists ---
  if ((path === "/v1/booklist/list/page" || path === "/v1/booklist/list/my") && method === "GET") {
    const isMy = path.endsWith("/my");
    const limit = Math.min(100, Math.max(1, Number(url.searchParams.get("limit") || 50)));
    const offset = Math.max(0, Number(url.searchParams.get("offset") || 0));
    const searchByCollect = url.searchParams.get("search_by_collect") === "true";
    const kw = (url.searchParams.get("keywords") || "").trim();
    const incTid = (url.searchParams.get("included_thread_id") || "").trim();
    const where = [];
    const params = [];
    if (isMy) {
      where.push("b.owner_id = ?");
      params.push(uid);
    } else if (searchByCollect) {
      where.push("EXISTS (SELECT 1 FROM user_collections c WHERE c.user_id = ? AND c.target_type = 2 AND c.target_id = b.booklist_id)");
      params.push(uid);
    } else {
      where.push("b.is_public = 1");
    }
    if (kw) {
      where.push("(b.title LIKE ? OR COALESCE(b.description,'') LIKE ?)");
      params.push(`%${kw}%`, `%${kw}%`);
    }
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
      "INSERT INTO booklists (booklist_id, owner_id, title, description, cover_image_url, is_public, display_type, item_count, collection_count, view_count, created_at, updated_at) VALUES (?,?,?,?,?,?,?,0,0,0,?,?)"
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
       WHERE bi.booklist_id = ? ORDER BY ${order} LIMIT ? OFFSET ?`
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
    let added = 0;
    for (const [i, item] of (body.items || []).entries()) {
      const tid = String(item?.thread_id || "").trim();
      if (!tid) continue;
      const iid = `bi-${crypto.randomUUID().replace(/-/g, "").slice(0, 12)}`;
      await db.prepare(
        "INSERT INTO booklist_items (item_id, booklist_id, thread_id, comment, display_order, added_at) VALUES (?,?,?,?,?,?) ON CONFLICT(booklist_id, thread_id) DO UPDATE SET comment = COALESCE(excluded.comment, booklist_items.comment), display_order = COALESCE(excluded.display_order, booklist_items.display_order)"
      ).bind(iid, bid, tid, item.comment || null, Number(item.display_order ?? i), now).run();
      added += 1;
    }
    await db.prepare("UPDATE booklists SET item_count = (SELECT COUNT(*) FROM booklist_items WHERE booklist_id = ?), updated_at = ? WHERE booklist_id = ?").bind(bid, now, bid).run();
    return jsonResponse({ ok: true, added }, 200, request, env);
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
    const tids = (body.thread_ids || []).map(String).filter(Boolean);
    if (tids.length) {
      const ph = tids.map(() => "?").join(",");
      await db.prepare(`DELETE FROM booklist_items WHERE booklist_id = ? AND thread_id IN (${ph})`).bind(bid, ...tids).run();
      await db.prepare("UPDATE booklists SET item_count = (SELECT COUNT(*) FROM booklist_items WHERE booklist_id = ?), updated_at = ? WHERE booklist_id = ?").bind(bid, nowIso(), bid).run();
    }
    return jsonResponse({ ok: true, removed: tids.length }, 200, request, env);
  }

  // --- Collections ---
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
      const tr = await db.prepare(`SELECT thread_id, channel_id, guild_id, title, reaction_count, reply_count, created_at, last_active_at, first_message_excerpt, thumbnail_urls_json FROM threads WHERE thread_id IN (${threadIds.map(() => "?").join(",")})`).bind(...threadIds).all();
      for (const t of tr.results || []) tMap.set(String(t.thread_id), { ...t, thumbnail_urls: safeJsonParse(t.thumbnail_urls_json, []) });
    }
    const bMap = new Map();
    if (blIds.length) {
      const br = await db.prepare(`SELECT * FROM booklists WHERE booklist_id IN (${blIds.map(() => "?").join(",")})`).bind(...blIds).all();
      for (const b of br.results || []) bMap.set(String(b.booklist_id), mapBooklistRow(b, true));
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
      "INSERT INTO user_collections (user_id, target_type, target_id, note, created_at) VALUES (?,?,?,?,?) ON CONFLICT(user_id, target_type, target_id) DO UPDATE SET note = excluded.note"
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

  // --- Follows ---
  if (path === "/v1/follows" && method === "GET") {
    const res = await db.prepare(
      `SELECT f.followed_at, f.last_viewed_at, f.thread_id, t.guild_id, t.channel_id, t.title,
              t.created_at, t.last_active_at, t.latest_update_at, t.latest_update_link,
              t.reaction_count, t.reply_count, t.first_message_excerpt, t.thumbnail_urls_json,
              a.author_id, a.name AS a_name, a.global_name AS a_global_name, a.display_name AS a_display_name, a.avatar_url AS a_avatar_url
       FROM thread_follows f
       LEFT JOIN threads t ON t.thread_id = f.thread_id
       LEFT JOIN authors a ON a.author_id = t.author_id
       WHERE f.user_id = ? ORDER BY COALESCE(t.latest_update_at, t.last_active_at, f.followed_at) DESC`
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
      "SELECT COUNT(*) AS cnt FROM thread_follows f JOIN threads t ON t.thread_id = f.thread_id WHERE f.user_id = ? AND f.last_viewed_at IS NOT NULL AND COALESCE(t.latest_update_at, t.last_active_at, '') > f.last_viewed_at"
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

  // --- Preferences ---
  if (path === "/v1/preferences" && method === "GET") {
    const gid = String(url.searchParams.get("guild_id") || "0");
    const row = await db.prepare("SELECT * FROM user_search_preferences WHERE user_id = ? AND guild_id = ?").bind(uid, gid).first();
    return jsonResponse(mapPrefsRow(row, uid, gid), 200, request, env);
  }

  if (path === "/v1/preferences" && method === "PUT") {
    const gid = String(url.searchParams.get("guild_id") || "0");
    const body = await request.json();
    const cur = mapPrefsRow(await db.prepare("SELECT * FROM user_search_preferences WHERE user_id = ? AND guild_id = ?").bind(uid, gid).first(), uid, gid);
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
        sort_method=excluded.sort_method, custom_base_sort=excluded.custom_base_sort`
    ).bind(
      uid, gid, JSON.stringify(asStrList(m.preferred_channels)), JSON.stringify(asStrList(m.include_authors)),
      JSON.stringify(asStrList(m.exclude_authors)), m.created_after || null, m.created_before || null,
      m.active_after || null, m.active_before || null, JSON.stringify(asStrList(m.include_tags)),
      JSON.stringify(asStrList(m.exclude_tags)), String(m.include_keywords || ""), String(m.exclude_keywords || ""),
      JSON.stringify(asStrList(m.exclude_keyword_exemption_markers)), String(m.preview_image_mode || "thumbnail"),
      Math.max(1, Math.min(100, Number(m.results_per_page || 20))), String(m.sort_method || "comprehensive"),
      String(m.custom_base_sort || "comprehensive")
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

  // --- Banners ---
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
    await db.prepare("INSERT INTO banner_items (banner_id, thread_id, title, cover_image_url, target_scope, applicant_id, status, display_order, created_at) VALUES (?,?,?,?,?,?,'approved',0,?)")
      .bind(bid, tid, String(body.title || ""), cover, String(body.target_scope || "global"), uid, nowIso()).run();
    return jsonResponse({ success: true, message: "已添加 Banner", application_id: bid, banner_id: bid }, 200, request, env);
  }

  // --- Full-Site Export / Import ---
  if (path === "/v1/data/export" && method === "GET") {
    const scope = url.searchParams.get("scope") || "personal";
    const d = {};
    if (["all", "personal", "booklists"].includes(scope)) {
      const bls = (await db.prepare("SELECT * FROM booklists WHERE owner_id = ? OR is_public = 1 ORDER BY created_at ASC").bind(uid).all()).results || [];
      d.booklists = bls.map((r) => mapBooklistRow(r));
      const ids = d.booklists.map((b) => b.booklist_id);
      if (ids.length) {
        d.booklist_items = (await db.prepare(`SELECT * FROM booklist_items WHERE booklist_id IN (${ids.map(() => "?").join(",")}) ORDER BY display_order ASC`).bind(...ids).all()).results || [];
      } else {
        d.booklist_items = [];
      }
    }
    if (["all", "personal", "collections"].includes(scope)) {
      d.user_collections = (await db.prepare("SELECT * FROM user_collections WHERE user_id = ? ORDER BY created_at ASC").bind(uid).all()).results || [];
    }
    if (["all", "personal", "follows"].includes(scope)) {
      d.thread_follows = (await db.prepare("SELECT * FROM thread_follows WHERE user_id = ? ORDER BY followed_at ASC").bind(uid).all()).results || [];
    }
    if (["all", "personal", "preferences"].includes(scope)) {
      const pr = await db.prepare("SELECT * FROM user_search_preferences WHERE user_id = ?").bind(uid).all();
      d.user_search_preferences = (pr.results || []).map((r) => mapPrefsRow(r, uid, String(r.guild_id)));
      const upr = await db.prepare("SELECT * FROM user_update_preferences WHERE user_id = ?").bind(uid).all();
      d.user_update_preferences = (upr.results || []).map((r) => ({ user_id: String(r.user_id), thread_id: String(r.thread_id), auto_sync: Boolean(r.auto_sync), no_remind: Boolean(r.no_remind) }));
    }
    if (["all", "personal", "banners"].includes(scope)) {
      d.banners = (await db.prepare("SELECT * FROM banner_items ORDER BY display_order ASC").all()).results || [];
    }
    if (["all", "index"].includes(scope)) {
      d.channels = (await db.prepare("SELECT * FROM channels ORDER BY channel_id ASC").all()).results || [];
      d.authors = (await db.prepare("SELECT * FROM authors ORDER BY author_id ASC").all()).results || [];
      const tRows = (await db.prepare("SELECT * FROM threads ORDER BY thread_id ASC").all()).results || [];
      const tTags = await fetchTagsByThreadIds(db, tRows.map((t) => String(t.thread_id)));
      d.threads = tRows.map((t) => formatThreadSummary(t, tTags.get(String(t.thread_id)) || []));
    }
    return jsonResponse({ format: BACKUP_FORMAT, compatible_with: COMPATIBLE_FORMATS, exported_at: nowIso(), scope, data: d }, 200, request, env);
  }

  if (path === "/v1/data/import" && method === "POST") {
    const mode = url.searchParams.get("mode") === "replace" ? "replace" : "merge";
    const remapOwner = url.searchParams.get("remap_owner") !== "false";
    const raw = await request.json();
    const norm = normalizeBackup(raw, remapOwner ? uid : null);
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
      if (norm.banners.length) stmts.push(db.prepare("DELETE FROM banner_items WHERE applicant_id = ?").bind(uid));
    }
    for (const b of norm.booklists) {
      stmts.push(db.prepare(
        "INSERT INTO booklists (booklist_id, owner_id, title, description, cover_image_url, is_public, display_type, item_count, collection_count, view_count, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(booklist_id) DO UPDATE SET title=excluded.title, description=excluded.description, cover_image_url=excluded.cover_image_url, is_public=excluded.is_public, display_type=excluded.display_type, updated_at=excluded.updated_at"
      ).bind(b.booklist_id, b.owner_id, b.title, b.description, b.cover_image_url, b.is_public, b.display_type, b.item_count, b.collection_count, b.view_count, b.created_at, b.updated_at));
    }
    for (const bi of norm.booklist_items) {
      stmts.push(db.prepare(
        "INSERT INTO booklist_items (item_id, booklist_id, thread_id, comment, display_order, added_at) VALUES (?,?,?,?,?,?) ON CONFLICT(booklist_id, thread_id) DO UPDATE SET comment=excluded.comment, display_order=excluded.display_order"
      ).bind(bi.item_id, bi.booklist_id, bi.thread_id, bi.comment, bi.display_order, bi.added_at));
    }
    for (const c of norm.user_collections) {
      stmts.push(db.prepare(
        "INSERT INTO user_collections (user_id, target_type, target_id, note, created_at) VALUES (?,?,?,?,?) ON CONFLICT(user_id, target_type, target_id) DO UPDATE SET note=excluded.note"
      ).bind(c.user_id, c.target_type, c.target_id, c.note, c.created_at));
    }
    for (const f of norm.thread_follows) {
      stmts.push(db.prepare(
        "INSERT INTO thread_follows (user_id, thread_id, followed_at, last_viewed_at) VALUES (?,?,?,?) ON CONFLICT(user_id, thread_id) DO UPDATE SET last_viewed_at=COALESCE(excluded.last_viewed_at, thread_follows.last_viewed_at)"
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
          preferred_channels_json=excluded.preferred_channels_json, include_tags_json=excluded.include_tags_json,
          exclude_tags_json=excluded.exclude_tags_json, include_keywords=excluded.include_keywords,
          exclude_keywords=excluded.exclude_keywords, preview_image_mode=excluded.preview_image_mode,
          results_per_page=excluded.results_per_page, sort_method=excluded.sort_method`
      ).bind(
        p.user_id, p.guild_id, JSON.stringify(p.preferred_channels), JSON.stringify(p.include_authors),
        JSON.stringify(p.exclude_authors), p.created_after, p.created_before, p.active_after, p.active_before,
        JSON.stringify(p.include_tags), JSON.stringify(p.exclude_tags), p.include_keywords, p.exclude_keywords,
        JSON.stringify(p.exclude_keyword_exemption_markers), p.preview_image_mode, p.results_per_page,
        p.sort_method, p.custom_base_sort
      ));
    }
    for (const u of norm.user_update_preferences) {
      stmts.push(db.prepare(
        "INSERT INTO user_update_preferences (user_id, thread_id, auto_sync, no_remind) VALUES (?,?,?,?) ON CONFLICT(user_id, thread_id) DO UPDATE SET auto_sync=excluded.auto_sync, no_remind=excluded.no_remind"
      ).bind(u.user_id, u.thread_id, u.auto_sync, u.no_remind));
    }
    for (const bn of norm.banners) {
      stmts.push(db.prepare(
        "INSERT INTO banner_items (banner_id, thread_id, title, cover_image_url, target_scope, applicant_id, status, display_order, created_at) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(banner_id) DO UPDATE SET title=excluded.title, cover_image_url=excluded.cover_image_url, status=excluded.status"
      ).bind(bn.banner_id, bn.thread_id, bn.title, bn.cover_image_url, bn.target_scope, bn.applicant_id, bn.status, bn.display_order, bn.created_at));
    }
    if (stmts.length) await db.batch(stmts);
    for (const b of norm.booklists) {
      await db.prepare("UPDATE booklists SET item_count = (SELECT COUNT(*) FROM booklist_items WHERE booklist_id = ?), collection_count = (SELECT COUNT(*) FROM user_collections WHERE target_type = 2 AND target_id = ?) WHERE booklist_id = ?")
        .bind(b.booklist_id, b.booklist_id, b.booklist_id).run();
    }
    const counts = Object.fromEntries(Object.entries(norm).map(([k, v]) => [k, v.length]));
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
    const status = (url.searchParams.get("status") || "").trim();
    const q = (url.searchParams.get("q") || "").trim();
    const where = [];
    const params = [];
    if (status) { where.push("status = ?"); params.push(status); }
    if (q) { where.push("(card_name LIKE ? OR notes LIKE ? OR asset_rel_path LIKE ?)"); const like = `%%`; params.push(like, like, like); }
    const sql = `SELECT * FROM cards ${where.length ? "WHERE " + where.join(" AND ") : ""} ORDER BY updated_ms DESC LIMIT ?`;
    params.push(limit);
    const res = await db.prepare(sql).bind(...params).all();
    return jsonResponse({ items: res.results || [], total: (res.results || []).length }, 200, request, env);
  }

  if (url.pathname === "/v1/reviews") {
    const limit = Math.min(500, Math.max(1, Number(url.searchParams.get("limit") || 100)));
    const lane = (url.searchParams.get("lane") || "").trim();
    const verdict = (url.searchParams.get("verdict") || "").trim();
    const where = [];
    const params = [];
    if (lane) { where.push("lane = ?"); params.push(lane); }
    if (verdict) { where.push("verdict = ?"); params.push(verdict); }
    const sql = `SELECT * FROM reviews ${where.length ? "WHERE " + where.join(" AND ") : ""} ORDER BY rank_score DESC LIMIT ?`;
    params.push(limit);
    const res = await db.prepare(sql).bind(...params).all();
    return jsonResponse({ items: res.results || [], total: (res.results || []).length }, 200, request, env);
  }

  if (url.pathname === "/v1/shortlist") {
    const limit = Math.min(500, Math.max(1, Number(url.searchParams.get("limit") || 100)));
    const lane = (url.searchParams.get("lane") || "").trim();
    const res = lane
      ? await db.prepare("SELECT * FROM shortlist WHERE lane = ? ORDER BY rank ASC LIMIT ?").bind(lane, limit).all()
      : await db.prepare("SELECT * FROM shortlist ORDER BY lane ASC, rank ASC LIMIT ?").bind(limit).all();
    return jsonResponse({ items: res.results || [], total: (res.results || []).length }, 200, request, env);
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

async function loadSyncConfig(env) {
  await env.DB.prepare("INSERT OR IGNORE INTO sync_config (id) VALUES (1)").run().catch(() => {});
  const row = await env.DB.prepare("SELECT * FROM sync_config WHERE id = 1").first().catch(() => null);
  const envChannels = String(env.DISCORD_FORUM_CHANNEL_IDS || "")
    .split(",").map((s) => s.trim()).filter(Boolean);
  const cfgChannels = safeJsonParse(row?.channel_ids_json, []);
  const cfgGuilds = safeJsonParse(row?.guild_ids_json, []);
  const authPrefix = row && row.auth_prefix !== null && row.auth_prefix !== undefined
    ? String(row.auth_prefix).trim()
    : String(env.DISCORD_AUTH_PREFIX ?? "").trim();
  return {
    enabled: row ? Boolean(row.enabled) : true,
    auth_prefix: authPrefix,
    guild_ids: Array.isArray(cfgGuilds) ? cfgGuilds.map(String).filter(Boolean) : [],
    channel_ids: Array.isArray(cfgChannels) && cfgChannels.length ? cfgChannels.map(String).filter(Boolean) : envChannels,
    min_interval_minutes: Math.max(15, Number(row?.min_interval_minutes || 180)),
    max_interval_minutes: Math.max(30, Number(row?.max_interval_minutes || 420)),
    channels_per_run: Math.min(10, Math.max(1, Number(row?.channels_per_run || env.CRON_CHANNELS_PER_RUN || 2))),
    threads_per_channel: Math.min(50, Math.max(1, Number(row?.threads_per_channel || env.CRON_THREADS_PER_CHANNEL || 25))),
    include_active_threads: row ? Boolean(row.include_active_threads) : true,
    backfill_archived: row ? Boolean(row.backfill_archived) : true,
    sync_images: row ? Boolean(row.sync_images) : false,
    next_run_after_ms: Number(row?.next_run_after_ms || 0),
    last_run_at: row?.last_run_at || null,
    last_result: safeJsonParse(row?.last_result_json, {}),
    token_configured: Boolean(String(env.DISCORD_TOKEN || env.DISCORD_BOT_TOKEN || "").trim()),
  };
}

async function upsertThreadFromDiscord(env, th, fallbackChannelId, nowIso) {
  const tid = String(th?.id || "");
  if (!tid) return false;
  const title = String(th.name || "");
  const titleTokens = tokenizeQuery(title).join(" ");
  await env.DB.prepare(
    `INSERT INTO threads (
      thread_id, guild_id, channel_id, author_id, title, created_at, last_active_at,
      is_archived, reply_count, title_tokens, primary_source, updated_at, is_deleted
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'cf_cron', ?, 0)
    ON CONFLICT(thread_id) DO UPDATE SET
      title = excluded.title,
      last_active_at = COALESCE(excluded.last_active_at, threads.last_active_at),
      is_archived = excluded.is_archived,
      reply_count = MAX(threads.reply_count, excluded.reply_count),
      title_tokens = excluded.title_tokens,
      updated_at = excluded.updated_at`,
  ).bind(
    tid,
    String(th.guild_id || ""),
    String(th.parent_id || fallbackChannelId || ""),
    String(th.owner_id || ""),
    title,
    th.thread_metadata?.create_timestamp || null,
    th.thread_metadata?.archive_timestamp || nowIso,
    th.thread_metadata?.archived ? 1 : 0,
    Number(th.message_count || 0),
    titleTokens,
    nowIso,
  ).run();
  return true;
}

async function runScheduledIndexSync(env, { force = false } = {}) {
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

  // Auto-discover channels & guilds from D1 if not explicitly overridden in sync_config
  const dbChannelsRes = await env.DB.prepare("SELECT channel_id, guild_id, archive_before_ts, last_reconciled_at FROM channels ORDER BY COALESCE(last_discovered_at, '') ASC, channel_id ASC").all();
  const dbChannels = dbChannelsRes.results || [];
  const channelMap = new Map(dbChannels.map((r) => [String(r.channel_id), r]));

  const channelIds = cfg.channel_ids.length
    ? cfg.channel_ids
    : dbChannels.map((r) => String(r.channel_id)).filter(Boolean);
  const guildIds = cfg.guild_ids.length
    ? cfg.guild_ids
    : [...new Set(dbChannels.map((r) => String(r.guild_id || "")).filter(Boolean))];

  const authHeader = cfg.auth_prefix ? ` ` : token;
  const headers = { Authorization: authHeader, "User-Agent": "OdysseiaIndexer/2.0" };
  const nowIso = new Date(nowMs).toISOString();

  let activeSynced = 0;
  let archivedSynced = 0;
  let rateLimited = false;
  const checkedChannels = [];
  const channelFilterSet = new Set(channelIds);

  // 1. Recent active threads (1 API call per guild covers all active posts across all forum channels)
  if (cfg.include_active_threads && guildIds.length) {
    for (const gid of guildIds) {
      const resp = await fetch(`https://discord.com/api/v10/guilds//threads/active`, { headers });
      if (resp.status === 429) { rateLimited = true; break; }
      if (!resp.ok) continue;
      const data = await resp.json();
      const threads = Array.isArray(data?.threads) ? data.threads : [];
      for (const th of threads) {
        const pid = String(th.parent_id || "");
        if (channelFilterSet.size && pid && !channelFilterSet.has(pid)) continue;
        if (await upsertThreadFromDiscord(env, th, pid, nowIso)) activeSynced += 1;
      }
    }
  }

  // 2. Rotating historical archived backfill (walks channels.archive_before_ts cursor)
  if (cfg.backfill_archived && !rateLimited && channelIds.length) {
    const selected = channelIds.slice(0, cfg.channels_per_run);
    for (const cid of selected) {
      checkedChannels.push(cid);
      const meta = channelMap.get(cid);
      const before = meta?.archive_before_ts ? `&before=` : "";
      const resp = await fetch(
        `https://discord.com/api/v10/channels//threads/archived/public?limit=`,
        { headers },
      );
      if (resp.status === 429) { rateLimited = true; break; }
      if (!resp.ok) continue;
      const data = await resp.json();
      const threads = Array.isArray(data?.threads) ? data.threads : [];
      let oldestArchiveTs = meta?.archive_before_ts || null;
      for (const th of threads) {
        if (await upsertThreadFromDiscord(env, th, cid, nowIso)) archivedSynced += 1;
        const ts = th.thread_metadata?.archive_timestamp || null;
        if (ts && (!oldestArchiveTs || ts < oldestArchiveTs)) oldestArchiveTs = ts;
      }
      const hasMore = Boolean(data?.has_more);
      await env.DB.prepare(
        `UPDATE channels SET
          archive_before_ts = ?,
          last_discovered_at = ?,
          last_reconciled_at = CASE WHEN ? = 0 THEN ? ELSE last_reconciled_at END
         WHERE channel_id = ?`,
      ).bind(hasMore ? oldestArchiveTs : null, nowIso, hasMore ? 1 : 0, nowIso, cid).run().catch(() => {});
    }
  }

  // Schedule next irregular jittered run
  const minM = cfg.min_interval_minutes;
  const maxM = Math.max(minM, cfg.max_interval_minutes);
  const jitterMin = minM + Math.floor(Math.random() * (maxM - minM + 1));
  const nextMs = nowMs + jitterMin * 60 * 1000;
  const result = {
    skipped: false,
    active_synced: activeSynced,
    archived_synced: archivedSynced,
    channels_checked: checkedChannels,
    rate_limited: rateLimited,
    next_run_in_minutes: jitterMin,
    next_run_after_iso: new Date(nextMs).toISOString(),
  };

  await env.DB.prepare(
    `UPDATE sync_config SET next_run_after_ms = ?, last_run_at = ?, last_result_json = ?, updated_at = ? WHERE id = 1`,
  ).bind(nextMs, nowIso, JSON.stringify(result), nowIso).run().catch(() => {});

  return result;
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
      if (isApi) {
        return jsonResponse({ detail: "Unauthorized" }, 401, request, env);
      }
      if ((env.AUTH_MODE || "cf_access") === "cf_access") {
        const hint = env.CF_ACCESS_TEAM_DOMAIN && env.CF_ACCESS_AUD
          ? "需要通过 Cloudflare Access 验证身份后访问。"
          : "站点已启用严格私有保护（fail-closed）：等待完成 Cloudflare Access Team Domain 与 AUD 绑定。";
        return new Response(
          `<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>访问受限</title><body style="background:#18191c;color:#e5e7eb;font-family:system-ui,sans-serif;display:grid;place-items:center;min-height:100vh;margin:0;padding:24px"><main style="max-width:440px;background:#2b2d31;padding:28px;border-radius:16px;border:1px solid #3f4147"><h1 style="margin:0 0 12px;font-size:20px">受保护的私有索引站</h1><p style="margin:0;color:#b5bac1;line-height:1.6">${hint}</p></main></body></html>`,
          { status: 401, headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" } }
        );
      }
    }

    // Serve SPA static assets for non-API requests
    if (!isApi && env.ASSETS) {
      return env.ASSETS.fetch(request);
    }

    if (url.pathname === "/v1/auth/me" && request.method === "GET") {
      return jsonResponse(principal, 200, request, env);
    }

    if (url.pathname === "/v1/meta/channels" && request.method === "GET") {
      const res = await env.DB.prepare("SELECT * FROM channels ORDER BY name ASC").all();
      const channels = (res.results || []).map((r) => ({
        channel_id: String(r.channel_id),
        guild_id: String(r.guild_id || ""),
        name: String(r.name || ""),
        kind: String(r.kind || "forum"),
        available_tags: safeJsonParse(r.available_tags_json, []),
      }));
      return jsonResponse(channels, 200, request, env);
    }

    if (url.pathname === "/v1/meta/tags" && request.method === "GET") {
      const limit = Math.min(1000, Math.max(1, Number(url.searchParams.get("limit") || 200)));
      const cid = (url.searchParams.get("channel_id") || "").trim();
      const res = cid
        ? await env.DB.prepare(
            "SELECT tt.tag_name AS name, COUNT(*) AS thread_count FROM thread_tags tt JOIN threads t ON t.thread_id = tt.thread_id WHERE t.channel_id = ? AND t.is_deleted = 0 GROUP BY tt.tag_name ORDER BY thread_count DESC LIMIT ?"
          ).bind(cid, limit).all()
        : await env.DB.prepare(
            "SELECT tt.tag_name AS name, COUNT(*) AS thread_count FROM thread_tags tt JOIN threads t ON t.thread_id = tt.thread_id WHERE t.is_deleted = 0 GROUP BY tt.tag_name ORDER BY thread_count DESC LIMIT ?"
          ).bind(limit).all();
      return jsonResponse({ tags: res.results || [] }, 200, request, env);
    }

    if (url.pathname === "/v1/sync/config" && request.method === "GET") {
      const cfg = await loadSyncConfig(env);
      return jsonResponse(cfg, 200, request, env);
    }

    if (url.pathname === "/v1/sync/config" && request.method === "PUT") {
      const body = await request.json();
      const cur = await loadSyncConfig(env);
      const next = {
        enabled: body.enabled !== undefined ? (body.enabled ? 1 : 0) : (cur.enabled ? 1 : 0),
        auth_prefix: body.auth_prefix !== undefined ? String(body.auth_prefix).trim() : cur.auth_prefix,
        guild_ids_json: JSON.stringify(Array.isArray(body.guild_ids) ? body.guild_ids.map(String).filter(Boolean) : cur.guild_ids),
        channel_ids_json: JSON.stringify(Array.isArray(body.channel_ids) ? body.channel_ids.map(String).filter(Boolean) : cur.channel_ids),
        min_interval_minutes: body.min_interval_minutes !== undefined ? Math.max(15, Number(body.min_interval_minutes)) : cur.min_interval_minutes,
        max_interval_minutes: body.max_interval_minutes !== undefined ? Math.max(30, Number(body.max_interval_minutes)) : cur.max_interval_minutes,
        channels_per_run: body.channels_per_run !== undefined ? Math.min(10, Math.max(1, Number(body.channels_per_run))) : cur.channels_per_run,
        threads_per_channel: body.threads_per_channel !== undefined ? Math.min(50, Math.max(1, Number(body.threads_per_channel))) : cur.threads_per_channel,
        include_active_threads: body.include_active_threads !== undefined ? (body.include_active_threads ? 1 : 0) : (cur.include_active_threads ? 1 : 0),
        backfill_archived: body.backfill_archived !== undefined ? (body.backfill_archived ? 1 : 0) : (cur.backfill_archived ? 1 : 0),
        sync_images: body.sync_images !== undefined ? (body.sync_images ? 1 : 0) : (cur.sync_images ? 1 : 0),
        next_run_after_ms: body.reset_timer ? 0 : cur.next_run_after_ms,
        updated_at: new Date().toISOString(),
      };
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
      return jsonResponse(await loadSyncConfig(env), 200, request, env);
    }

    if (url.pathname === "/v1/sync/trigger" && request.method === "POST") {
      const force = url.searchParams.get("force") !== "0";
      const result = await runScheduledIndexSync(env, { force });
      return jsonResponse(result, 200, request, env);
    }

    if (url.pathname === "/v1/search" && request.method === "POST") {
      return handleSearch(request, env);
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
         FROM threads t LEFT JOIN authors a ON a.author_id = t.author_id WHERE t.thread_id = ?`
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
      const results = [];
      for (const item of (body.items || []).slice(0, 20)) {
        const tid = String(item.thread_id || "");
        const prev = refreshCooldown.get(tid) || 0;
        if (prev && now - prev < 180000) {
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

    const personalRes = await handlePersonalRoutes(url, request, env, principal);
    if (personalRes) return personalRes;

    return jsonResponse({ detail: "Not found" }, 404, request, env);
  },
  async scheduled(_event, env, ctx) {
    ctx.waitUntil(runScheduledIndexSync(env));
  },
};
