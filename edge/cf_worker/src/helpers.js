/**
 * Pure helper utilities for Odysseia Edge Worker (zero dependencies).
 * Shared by routing, search DSL, D1 batching, and backup normalization.
 */

export const COLLECTION_TYPE_THREAD = 1;
export const COLLECTION_TYPE_BOOKLIST = 2;
export const BACKUP_FORMAT = "odysseia-backup-v2";
export const COMPATIBLE_FORMATS = ["odysseia-backup-v2", "odysseia-forum-v1", "odysseia-crawler-v2"];
export const DEFAULT_EXEMPTION_MARKERS = ["禁", "🈲"];
export const D1_IN_CHUNK_SIZE = 80;
export const D1_BATCH_CHUNK_SIZE = 80;

export function corsHeaders(request, env) {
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

export function jsonResponse(payload, status, request, env) {
  const h = corsHeaders(request, env);
  h.set("Content-Type", "application/json; charset=utf-8");
  return new Response(JSON.stringify(payload), { status, headers: h });
}

export function nowIso() {
  return new Date().toISOString();
}

export function safeJsonParse(raw, fallback) {
  if (raw === null || raw === undefined || raw === "") return fallback;
  if (typeof raw !== "string") return raw;
  try {
    return JSON.parse(raw);
  } catch {
    return fallback;
  }
}

export function chunkArray(items, chunkSize = D1_IN_CHUNK_SIZE) {
  const size = Math.max(1, Number(chunkSize) || D1_IN_CHUNK_SIZE);
  const out = [];
  for (let i = 0; i < items.length; i += size) {
    out.push(items.slice(i, i + size));
  }
  return out;
}

export async function runInBatches(db, stmts, batchSize = D1_BATCH_CHUNK_SIZE) {
  for (const chunk of chunkArray(stmts, batchSize)) {
    if (chunk.length) await db.batch(chunk);
  }
}

export async function queryAllInChunks(db, buildSql, ids, extraBinds = [], chunkSize = D1_IN_CHUNK_SIZE) {
  if (!ids || !ids.length) return [];
  const results = [];
  for (const chunk of chunkArray(ids, chunkSize)) {
    const ph = chunk.map(() => "?").join(",");
    const res = await db.prepare(buildSql(ph)).bind(...chunk, ...extraBinds).all();
    if (Array.isArray(res?.results)) results.push(...res.results);
  }
  return results;
}

export function b64urlToBytes(str) {
  const pad = "=".repeat((4 - (str.length % 4)) % 4);
  const bin = atob(str.replace(/-/g, "+").replace(/_/g, "/") + pad);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
  return bytes;
}

export function b64urlToJson(str) {
  return JSON.parse(new TextDecoder().decode(b64urlToBytes(str)));
}

export function timingSafeEqual(a, b) {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i += 1) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

export function getCookie(request, name) {
  const cookie = request.headers.get("Cookie") || "";
  for (const part of cookie.split(";")) {
    const idx = part.indexOf("=");
    if (idx === -1) continue;
    if (part.slice(0, idx).trim() === name) return part.slice(idx + 1).trim();
  }
  return "";
}

export function normalizeTeamDomain(raw) {
  const val = String(raw || "").trim().replace(/\/+$/, "");
  if (!val) return "";
  return val.startsWith("https://") ? val : `https://${val}`;
}

export function asStrList(v) {
  if (Array.isArray(v)) return v.map((x) => String(x).trim()).filter(Boolean);
  if (typeof v === "string") {
    const s = v.trim();
    if (!s) return [];
    const parsed = safeJsonParse(s, null);
    if (Array.isArray(parsed)) return parsed.map((x) => String(x).trim()).filter(Boolean);
    return s.split(",").map((x) => x.trim()).filter(Boolean);
  }
  return [];
}

export function asIso(v, fallback) {
  if (!v) return fallback;
  if (typeof v === "number") {
    const ms = v > 1e12 ? v : v * 1000;
    return new Date(ms).toISOString();
  }
  return String(v);
}

export function tokenizeQuery(text) {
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

export function ftsQuote(tok) {
  return `"${String(tok).replace(/"/g, '""')}"`;
}

/**
 * Parse `author:`, exact `"phrase"`, `-exclude`, and plain terms (parity with ody_core.query_dsl).
 */
export function parseKeywordsDsl(raw) {
  if (!raw || typeof raw !== "string") {
    return { terms: [], phrases: [], excludes: [], authorName: null };
  }
  const text = raw.replace(/[\x00-\x08\x0b\x0c\x0e-\x1f]/g, "").slice(0, 500).trim();
  let authorName = null;
  const phrases = [];
  const excludes = [];
  const used = new Set();

  const markRange = (start, end) => {
    for (let i = start; i < end; i += 1) used.add(i);
  };

  for (const m of text.matchAll(/author:\s*(?:"([^"]+)"|(\S+))/gi)) {
    const val = (m[1] || m[2] || "").trim();
    if (val) authorName = val;
    markRange(m.index, m.index + m[0].length);
  }
  for (const m of text.matchAll(/"([^"]+)"/g)) {
    if (!used.has(m.index)) {
      const val = m[1].trim();
      if (val) phrases.push(val);
      markRange(m.index, m.index + m[0].length);
    }
  }
  for (const m of text.matchAll(/-(\S+)/g)) {
    if (!used.has(m.index) && (m.index === 0 || text[m.index - 1] !== ":")) {
      const val = m[1].trim();
      if (val) excludes.push(val);
      markRange(m.index, m.index + m[0].length);
    }
  }

  const remaining = [];
  let buf = "";
  for (let i = 0; i < text.length; i += 1) {
    if (used.has(i)) {
      if (buf.trim()) remaining.push(buf.trim());
      buf = "";
    } else {
      buf += text[i];
    }
  }
  if (buf.trim()) remaining.push(buf.trim());

  const terms = remaining.join(" ").split(/\s+/).filter(Boolean);
  return { terms, phrases, excludes, authorName };
}

export function parseIntRange(raw) {
  if (!raw) return [null, null];
  const norm = String(raw)
    .trim()
    .replace(/，/g, ",")
    .replace(/（/g, "(")
    .replace(/）/g, ")")
    .replace(/【/g, "[")
    .replace(/】/g, "]");
  const m = norm.match(/^([\[(])\s*(-?\d*)\s*,\s*(-?\d*)\s*([\])])$/);
  if (!m) return [null, null];
  const minVal = m[2] ? Number(m[2]) + (m[1] === "(" ? 1 : 0) : null;
  const maxVal = m[3] ? Number(m[3]) - (m[4] === ")" ? 1 : 0) : null;
  if (minVal !== null && maxVal !== null && minVal > maxVal) return [null, null];
  return [minVal, maxVal];
}

export function parseDateFilter(raw, isEnd = false) {
  if (!raw) return null;
  const text = String(raw).trim();
  const abs = text.match(/^(\d{4})[\s/—．.\-]+(\d{1,2})[\s/—．.\-]+(\d{1,2})$/);
  if (abs) {
    const y = abs[1];
    const mo = abs[2].padStart(2, "0");
    const d = abs[3].padStart(2, "0");
    return { dateOnly: `${y}-${mo}-${d}`, isEnd };
  }
  const rel = text.match(/^([+-]?)\s*(\d+)\s*(d|day|天|w|week|周|星期|y|year|年)$/i);
  if (rel) {
    const sign = rel[1] === "+" ? 1 : -1;
    const num = Number(rel[2]);
    const unit = rel[3].toLowerCase();
    const days = ["w", "week", "周", "星期"].includes(unit)
      ? num * 7
      : ["y", "year", "年"].includes(unit)
        ? num * 365
        : num;
    const dt = new Date(Date.now() + sign * days * 86400 * 1000);
    return { dateOnly: dt.toISOString().slice(0, 10), isEnd };
  }
  if (/^\d{4}-\d{2}-\d{2}T/.test(text)) {
    return { iso: text, isEnd };
  }
  return null;
}

export function resolveVirtualTags({ channelIds, includeTags, excludeTags, channelMappings }) {
  const chs = Array.isArray(channelIds) ? channelIds.map(String).filter(Boolean) : [];
  const inc = Array.isArray(includeTags) ? includeTags.map(String).filter(Boolean) : [];
  const exc = Array.isArray(excludeTags) ? excludeTags.map(String).filter(Boolean) : [];
  if (!channelMappings || typeof channelMappings !== "object" || chs.length !== 1) {
    return { effectiveChannels: chs, realInc: inc, realExc: exc, virtualTags: [], chToVirtual: {} };
  }
  const origin = chs[0];
  const rules = Array.isArray(channelMappings[origin]) ? channelMappings[origin] : [];
  if (!rules.length) {
    return { effectiveChannels: chs, realInc: inc, realExc: exc, virtualTags: [], chToVirtual: {} };
  }

  const lookup = new Map();
  const virtualTags = [];
  for (const r of rules) {
    if (!r || !r.tag_name) continue;
    const name = String(r.tag_name);
    const srcs = new Set(Array.isArray(r.source_channel_ids) ? r.source_channel_ids.map(String) : []);
    lookup.set(name, srcs);
    virtualTags.push(name);
  }
  const incV = inc.filter((t) => lookup.has(t));
  const excV = exc.filter((t) => lookup.has(t));
  const realInc = inc.filter((t) => !lookup.has(t));
  const realExc = exc.filter((t) => !lookup.has(t));

  const excludedCh = new Set();
  for (const vt of excV) {
    for (const cid of lookup.get(vt) || []) excludedCh.add(cid);
  }

  let effectiveChannels;
  if (incV.length) {
    let inter = null;
    for (const vt of incV) {
      const s = lookup.get(vt) || new Set();
      inter = inter === null ? new Set(s) : new Set([...inter].filter((x) => s.has(x)));
    }
    effectiveChannels = [...(inter || [])].filter((c) => !excludedCh.has(c)).sort();
  } else {
    const union = new Set();
    for (const s of lookup.values()) {
      for (const cid of s) {
        if (!excludedCh.has(cid)) union.add(cid);
      }
    }
    effectiveChannels = [origin, ...[...union].sort()];
  }

  const chToVirtual = {};
  for (const [name, srcs] of lookup.entries()) {
    for (const cid of srcs) {
      if (!chToVirtual[cid]) chToVirtual[cid] = [];
      chToVirtual[cid].push(name);
    }
  }
  return { effectiveChannels, realInc, realExc, virtualTags, chToVirtual };
}

export function computeUcb1(reaction, display, totalDisplay, w = 1.0, c = 1.0) {
  const x = Math.max(0, Number(reaction || 0));
  const n = Number(display || 0) > 0 ? Number(display) : 1.0;
  const bigN = Math.max(1, Number(totalDisplay || 1));
  return Number(w) * (x / n) + Number(c) * Math.sqrt(Math.log(bigN) / n);
}

export function formatThreadSummary(r, tags, chToVirtual = {}) {
  const cid = String(r.channel_id || "");
  return {
    thread_id: String(r.thread_id),
    guild_id: String(r.guild_id || ""),
    channel_id: cid,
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
    virtual_tags: chToVirtual[cid] || [],
    has_card: Boolean(r.has_card),
    is_rebuild: Boolean(r.is_rebuild),
    rebuild_status: String(r.rebuild_status || "normal"),
    is_deleted: Boolean(r.is_deleted),
  };
}

export async function fetchTagsByThreadIds(db, threadIds) {
  const map = new Map();
  if (!threadIds || !threadIds.length) return map;
  const rows = await queryAllInChunks(
    db,
    (ph) => `SELECT thread_id, tag_name FROM thread_tags WHERE thread_id IN (${ph}) ORDER BY tag_name ASC`,
    threadIds.map(String),
  );
  for (const row of rows) {
    const tid = String(row.thread_id);
    if (!map.has(tid)) map.set(tid, []);
    map.get(tid).push(String(row.tag_name));
  }
  return map;
}

export function mapBooklistRow(r, collected = false) {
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

export function mapPrefsRow(r, userId, guildId, defaultMarkers = DEFAULT_EXEMPTION_MARKERS) {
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
      exclude_keyword_exemption_markers: [...defaultMarkers],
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
    exclude_keyword_exemption_markers: safeJsonParse(r.exclude_keyword_exemption_markers_json, [...defaultMarkers]),
    preview_image_mode: String(r.preview_image_mode || "thumbnail"),
    results_per_page: Number(r.results_per_page || 20),
    sort_method: String(r.sort_method || "comprehensive"),
    custom_base_sort: String(r.custom_base_sort || "comprehensive"),
  };
}

export function normalizeBackup(raw, ownerOverride, defaultMarkers = DEFAULT_EXEMPTION_MARKERS) {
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
    sync_config: data.sync_config && typeof data.sync_config === "object" ? data.sync_config : null,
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
    const markers = asStrList(x.exclude_keyword_exemption_markers || x.exclude_keyword_exemption_markers_json);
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
      exclude_keyword_exemption_markers: markers.length ? markers : [...defaultMarkers],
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
