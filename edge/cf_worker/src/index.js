/**
 * Odysseia Indexer Edge Worker — implements contracts/api.openapi.json v2.0.0.
 * Zero Bot Gateway, zero Discord 429 amplification, D1 FTS5 + R2 covers + 3-mode auth.
 */

const memoryRoleCache = new Map();
const refreshCooldown = new Map();

function corsHeaders(env) {
  const origin = env.FRONTEND_ORIGIN || "*";
  const h = new Headers({
    "Access-Control-Allow-Origin": origin,
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Authorization, X-API-Key, CF-Access-Jwt-Assertion",
  });
  if (origin !== "*") h.set("Access-Control-Allow-Credentials", "true");
  return h;
}

function jsonResponse(payload, status, env) {
  const h = corsHeaders(env);
  h.set("Content-Type", "application/json; charset=utf-8");
  return new Response(JSON.stringify(payload), { status, headers: h });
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

function getCookie(request, name) {
  const cookie = request.headers.get("Cookie") || "";
  for (const part of cookie.split(";")) {
    const [k, ...v] = part.trim().split("=");
    if (k === name) return v.join("=");
  }
  return "";
}

async function authenticate(request, env) {
  const mode = env.AUTH_MODE || "cf_access";

  if (mode === "cf_access") {
    const assertion = request.headers.get("CF-Access-Jwt-Assertion") || getCookie(request, "CF_Authorization");
    if (!assertion || assertion.split(".").length !== 3) return null;
    try {
      const payload = b64urlToJson(assertion.split(".")[1]);
      if (!payload.exp || payload.exp <= Math.floor(Date.now() / 1000)) return null;
      if (env.CF_ACCESS_AUD) {
        const aud = Array.isArray(payload.aud) ? payload.aud : [payload.aud];
        if (!aud.includes(env.CF_ACCESS_AUD)) return null;
      }
      const subject = String(payload.sub || payload.email || "");
      if (!subject) return null;
      return { subject, provider: "cf_access", display_name: String(payload.email || subject), roles: [] };
    } catch {
      return null;
    }
  }

  if (mode === "api_token") {
    const expected = String(env.API_TOKEN || "").trim();
    if (!expected) return null;
    const auth = request.headers.get("Authorization") || "";
    const candidate = (auth.toLowerCase().startsWith("bearer ") ? auth.slice(7).trim() : "")
      || (request.headers.get("X-API-Key") || "").trim()
      || getCookie(request, "ody_token").trim();
    if (!candidate || !timingSafeEqual(candidate, expected)) return null;
    return { subject: "api-token-user", provider: "api_token", display_name: "Owner", roles: [] };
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
  const lower = text.toLowerCase().trim();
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

function computeUcb1(reaction, display, totalDisplay, w = 1.0, c = 1.0) {
  const x = Math.max(0, Number(reaction || 0));
  const n = Number(display || 0) > 0 ? Number(display) : 1.0;
  const bigN = Math.max(1, Number(totalDisplay || 1));
  return w * (x / n) + c * Math.sqrt(Math.log(bigN) / n);
}

async function handleSearch(request, env) {
  const q = await request.json();
  const limit = Math.min(100, Math.max(1, Number(q.limit || 24)));
  const offset = Math.max(0, Number(q.offset || 0));
  const where = ["t.is_deleted = 0"];
  const params = [];

  if (Array.isArray(q.channel_ids) && q.channel_ids.length) {
    where.push(`t.channel_id IN (${q.channel_ids.map(() => "?").join(",")})`);
    params.push(...q.channel_ids.map(String));
  }
  if (Array.isArray(q.exclude_thread_ids) && q.exclude_thread_ids.length) {
    where.push(`t.thread_id NOT IN (${q.exclude_thread_ids.map(() => "?").join(",")})`);
    params.push(...q.exclude_thread_ids.map(String));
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
  if (q.keywords) {
    const toks = tokenizeQuery(String(q.keywords));
    if (toks.length) {
      where.push("t.rowid IN (SELECT rowid FROM thread_fts WHERE thread_fts MATCH ?)");
      params.push(toks.map(ftsQuote).join(" AND "));
    }
  }

  const whereSql = where.join(" AND ");
  const countRow = await env.DB.prepare(`SELECT COUNT(*) AS cnt FROM threads t WHERE ${whereSql}`).bind(...params).first();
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
    const res = await env.DB.prepare(
      `SELECT t.*, a.name AS a_name, a.global_name AS a_global_name, a.display_name AS a_display_name, a.avatar_url AS a_avatar_url
       FROM threads t LEFT JOIN authors a ON a.author_id = t.author_id WHERE ${whereSql}`
    ).bind(...params).all();
    const list = (res.results || []).map((r) => ({
      score: computeUcb1(r.reaction_count, r.display_count, 100),
      row: r,
    }));
    list.sort((a, b) => (dir === "DESC" ? b.score - a.score : a.score - b.score));
    rows = list.slice(offset, offset + limit).map((x) => x.row);
  } else {
    const orderCol = sortMap[q.sort_method] || "t.last_active_at";
    const res = await env.DB.prepare(
      `SELECT t.*, a.name AS a_name, a.global_name AS a_global_name, a.display_name AS a_display_name, a.avatar_url AS a_avatar_url
       FROM threads t LEFT JOIN authors a ON a.author_id = t.author_id
       WHERE ${whereSql} ORDER BY ${orderCol} ${dir}, t.thread_id DESC LIMIT ? OFFSET ?`
    ).bind(...params, limit, offset).all();
    rows = res.results || [];
  }

  const results = [];
  for (const r of rows) {
    const trows = await env.DB.prepare("SELECT tag_name FROM thread_tags WHERE thread_id = ? ORDER BY tag_name ASC")
      .bind(r.thread_id).all();
    results.push({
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
      thumbnail_urls: JSON.parse(r.thumbnail_urls_json || "[]"),
      cover_key: r.cover_key || null,
      tags: (trows.results || []).map((t) => String(t.tag_name)),
      virtual_tags: [],
      has_card: Boolean(r.has_card),
      is_rebuild: Boolean(r.is_rebuild),
      rebuild_status: String(r.rebuild_status || "normal"),
      is_deleted: Boolean(r.is_deleted),
    });
  }

  return jsonResponse({ total, limit, offset, results, available_tags: [], virtual_tags: [] }, 200, env);
}

export default {
  async fetch(request, env) {
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: corsHeaders(env) });
    }

    const url = new URL(request.url);
    if (url.pathname === "/v1/health") {
      const row = await env.DB.prepare("SELECT COUNT(*) AS cnt FROM threads").first();
      return jsonResponse({ status: "ok", adapter: "d1", thread_count: Number(row?.cnt || 0) }, 200, env);
    }

    const principal = await authenticate(request, env);
    if (!principal) {
      return jsonResponse({ detail: "Unauthorized" }, 401, env);
    }

    if (url.pathname === "/v1/auth/me" && request.method === "GET") {
      return jsonResponse(principal, 200, env);
    }

    if (url.pathname === "/v1/meta/channels" && request.method === "GET") {
      const res = await env.DB.prepare("SELECT * FROM channels ORDER BY name ASC").all();
      const channels = (res.results || []).map((r) => ({
        channel_id: String(r.channel_id),
        guild_id: String(r.guild_id || ""),
        name: String(r.name || ""),
        kind: String(r.kind || "forum"),
        available_tags: JSON.parse(r.available_tags_json || "[]"),
      }));
      return jsonResponse(channels, 200, env);
    }

    if (url.pathname === "/v1/meta/tags" && request.method === "GET") {
      const limit = Math.min(1000, Math.max(1, Number(url.searchParams.get("limit") || 200)));
      const res = await env.DB.prepare(
        "SELECT tag_name AS name, COUNT(*) AS thread_count FROM thread_tags GROUP BY tag_name ORDER BY thread_count DESC LIMIT ?"
      ).bind(limit).all();
      return jsonResponse({ tags: res.results || [] }, 200, env);
    }

    if (url.pathname === "/v1/search" && request.method === "POST") {
      return await handleSearch(request, env);
    }

    if (url.pathname.startsWith("/v1/threads/") && request.method === "GET") {
      const tid = decodeURIComponent(url.pathname.slice("/v1/threads/".length));
      const row = await env.DB.prepare("SELECT * FROM threads WHERE thread_id = ?").bind(tid).first();
      if (!row) return jsonResponse({ detail: "Thread not found" }, 404, env);
      const trows = await env.DB.prepare("SELECT tag_name FROM thread_tags WHERE thread_id = ?").bind(tid).all();
      return jsonResponse({
        ...row,
        thumbnail_urls: JSON.parse(row.thumbnail_urls_json || "[]"),
        card_meta: JSON.parse(row.card_meta_json || "{}"),
        tags: (trows.results || []).map((t) => String(t.tag_name)),
      }, 200, env);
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
          thumbnail_urls: row ? JSON.parse(row.thumbnail_urls_json || "[]") : [],
        });
      }
      return jsonResponse({ results }, 200, env);
    }

    if (url.pathname.startsWith("/v1/media/") && request.method === "GET" && env.COVERS) {
      const key = decodeURIComponent(url.pathname.slice("/v1/media/".length));
      const obj = await env.COVERS.get(key);
      if (!obj) return jsonResponse({ detail: "Cover not found" }, 404, env);
      const h = corsHeaders(env);
      h.set("Content-Type", obj.httpMetadata?.contentType || "image/webp");
      h.set("Cache-Control", "public, max-age=86400");
      return new Response(obj.body, { status: 200, headers: h });
    }

    return jsonResponse({ detail: "Not found" }, 404, env);
  },
};
