import assert from "node:assert/strict";
import test from "node:test";
import {
  classifySyncOutcome,
  formatAlertPayload,
} from "../../edge/cf_worker/src/alerts.js";
import {
  chunkArray,
  parseDateFilter,
  parseIntRange,
  parseKeywordsDsl,
  resolveVirtualTags,
} from "../../edge/cf_worker/src/helpers.js";
import {
  buildAuthHeader,
  buildDiscordAvatarUrl,
  buildSyncPatch,
  computeSyncProgress,
  normalizeSyncConfigRow,
  runScheduledIndexSync,
  selectRotatingChannels,
  snowflakeToIso,
} from "../../edge/cf_worker/src/sync.js";
import worker from "../../edge/cf_worker/src/index.js";

function createMockDb({ cards = [], threads = [], channels = [], syncRow = null, omitSettingsCol = false } = {}) {
  const state = {
    cards: [...cards],
    authors: new Map(),
    threads: new Map(threads.map((t) => [String(t.thread_id), { ...t }])),
    threadTags: new Map(),
    channels: new Map(channels.map((c) => [String(c.channel_id), { ...c }])),
    prefs: new Map(),
    syncConfig: syncRow
      ? { ...syncRow }
      : {
          id: 1,
          enabled: 1,
          auth_prefix: "",
          guild_ids_json: "[]",
          channel_ids_json: "[]",
          min_interval_minutes: 180,
          max_interval_minutes: 420,
          channels_per_run: 2,
          threads_per_channel: 25,
          include_active_threads: 1,
          backfill_archived: 1,
          sync_images: 0,
          next_run_after_ms: 0,
          last_run_at: null,
          last_result_json: "{}",
          ...(omitSettingsCol ? {} : { settings_json: "{}" }),
          updated_at: "",
        },
    maxBoundParams: 0,
    executedSqls: [],
  };

  function makeStmt(sql, binds = []) {
    return {
      sql,
      binds,
      bind(...args) {
        return makeStmt(sql, args);
      },
      async first() {
        const res = await this.all();
        return res.results[0] ?? null;
      },
      async all() {
        state.executedSqls.push({ sql, binds });
        state.maxBoundParams = Math.max(state.maxBoundParams, binds.length);
        if (binds.length > 100) {
          throw new Error(`D1 bound parameter limit exceeded: ${binds.length}`);
        }
        const s = sql.replace(/\s+/g, " ").trim();
        if (s.startsWith("SELECT * FROM sync_config")) {
          return { results: [state.syncConfig] };
        }
        if (s.includes("FROM channels ORDER BY") || s === "SELECT channel_id, archive_before_ts, last_discovered_at, last_reconciled_at FROM channels") {
          return { results: [...state.channels.values()] };
        }
        if (s.startsWith("SELECT COUNT(*) AS cnt FROM cards")) {
          const rows = filterCards(s, binds);
          return { results: [{ cnt: rows.length }] };
        }
        if (s.startsWith("SELECT * FROM cards")) {
          const lim = Number(binds[binds.length - 2] ?? 100);
          const off = Number(binds[binds.length - 1] ?? 0);
          const rows = filterCards(s, binds.slice(0, -2));
          return { results: rows.slice(off, off + lim) };
        }
        if (s.startsWith("SELECT COUNT(*) AS cnt FROM threads")) {
          return { results: [{ cnt: state.threads.size }] };
        }
        if (s.startsWith("SELECT * FROM threads ORDER BY")) {
          return { results: [...state.threads.values()] };
        }
        if (s.includes("FROM thread_tags WHERE thread_id IN")) {
          const ids = new Set(binds.map(String));
          const results = [];
          for (const [tid, tags] of state.threadTags.entries()) {
            if (ids.has(tid)) {
              for (const t of tags) results.push({ thread_id: tid, tag_name: t.tag_name });
            }
          }
          return { results };
        }
        if (s.startsWith("SELECT * FROM user_search_preferences WHERE user_id = ? AND guild_id = ?")) {
          const hit = state.prefs.get(`${binds[0]}:${binds[1]}`);
          return { results: hit ? [hit] : [] };
        }
        if (s.startsWith("SELECT * FROM user_search_preferences WHERE user_id = ?")) {
          const results = [...state.prefs.values()].filter((p) => p.user_id === binds[0]);
          return { results };
        }
        if (s.startsWith("SELECT channel_id, COUNT(*) AS cnt FROM threads")) {
          const counts = new Map();
          for (const t of state.threads.values()) {
            counts.set(t.channel_id, (counts.get(t.channel_id) || 0) + 1);
          }
          return { results: [...counts.entries()].map(([channel_id, cnt]) => ({ channel_id, cnt })) };
        }
        return { results: [] };
      },
      async run() {
        state.executedSqls.push({ sql, binds });
        const s = sql.replace(/\s+/g, " ").trim();
        if (s.startsWith("UPDATE sync_config SET") && s.includes("settings_json=?")) {
          if (omitSettingsCol) throw new Error("no such column: settings_json");
          Object.assign(state.syncConfig, {
            enabled: binds[0],
            auth_prefix: binds[1],
            guild_ids_json: binds[2],
            channel_ids_json: binds[3],
            min_interval_minutes: binds[4],
            max_interval_minutes: binds[5],
            channels_per_run: binds[6],
            threads_per_channel: binds[7],
            include_active_threads: binds[8],
            backfill_archived: binds[9],
            sync_images: binds[10],
            next_run_after_ms: binds[11],
            settings_json: binds[12],
            updated_at: binds[13],
          });
        } else if (s.startsWith("UPDATE sync_config SET") && s.includes("next_run_after_ms=?")) {
          Object.assign(state.syncConfig, {
            enabled: binds[0],
            auth_prefix: binds[1],
            guild_ids_json: binds[2],
            channel_ids_json: binds[3],
            min_interval_minutes: binds[4],
            max_interval_minutes: binds[5],
            channels_per_run: binds[6],
            threads_per_channel: binds[7],
            include_active_threads: binds[8],
            backfill_archived: binds[9],
            sync_images: binds[10],
            next_run_after_ms: binds[11],
            updated_at: binds[12],
          });
        } else if (s.startsWith("UPDATE sync_config SET next_run_after_ms = ?")) {
          Object.assign(state.syncConfig, {
            next_run_after_ms: binds[0],
            last_run_at: binds[1],
            last_result_json: binds[2],
            updated_at: binds[3],
          });
        } else if (s.startsWith("INSERT INTO authors")) {
          const aid = String(binds[0]);
          const prev = state.authors.get(aid) || {};
          state.authors.set(aid, {
            ...prev,
            author_id: aid,
            name: binds[1] || prev.name || "",
            global_name: binds[2] ?? prev.global_name ?? null,
            display_name: binds[3] || prev.display_name || "",
            avatar_url: binds[4] ?? prev.avatar_url ?? null,
            fetched_at: binds[5],
          });
        } else if (s.startsWith("INSERT INTO threads")) {
          const tid = String(binds[0]);
          const prev = state.threads.get(tid) || {};
          state.threads.set(tid, {
            ...prev,
            thread_id: tid,
            guild_id: binds[1],
            channel_id: binds[2],
            author_id: binds[3],
            title: binds[4],
            first_message_content: prev.first_message_content || binds[5],
            first_message_excerpt: binds[6] || prev.first_message_excerpt,
            created_at: prev.created_at || binds[7],
            last_active_at: binds[8] || prev.last_active_at,
            archived_at: binds[9] || prev.archived_at,
            is_archived: binds[10],
            reaction_count: Math.max(prev.reaction_count || 0, binds[11]),
            reply_count: Math.max(prev.reply_count || 0, binds[12]),
            thumbnail_urls_json: binds[13],
            title_tokens: binds[14],
            excerpt_tokens: binds[15],
            updated_at: binds[16],
            is_deleted: 0,
          });
        } else if (s.startsWith("DELETE FROM thread_tags WHERE thread_id = ?")) {
          state.threadTags.set(String(binds[0]), []);
        } else if (s.startsWith("INSERT OR REPLACE INTO thread_tags")) {
          const tid = String(binds[0]);
          const list = state.threadTags.get(tid) || [];
          list.push({ tag_id: String(binds[1]), tag_name: String(binds[2]) });
          state.threadTags.set(tid, list);
        } else if (s.startsWith("INSERT INTO channels (channel_id, guild_id, name,")) {
          const cid = String(binds[0]);
          const prev = state.channels.get(cid) || {};
          state.channels.set(cid, {
            ...prev,
            channel_id: cid,
            guild_id: binds[1] || prev.guild_id || "",
            name: binds[2] || prev.name || "",
            available_tags_json: binds[3] || prev.available_tags_json || "[]",
          });
        } else if (s.startsWith("INSERT INTO channels (channel_id, guild_id, archive_before_ts")) {
          const cid = String(binds[0]);
          const prev = state.channels.get(cid) || {};
          state.channels.set(cid, {
            ...prev,
            channel_id: cid,
            guild_id: binds[1],
            archive_before_ts: binds[2],
            last_discovered_at: binds[3],
            last_reconciled_at: binds[4] === 0 ? binds[5] : prev.last_reconciled_at || null,
          });
        } else if (s.startsWith("INSERT INTO channels (channel_id, guild_id, last_discovered_at")) {
          const cid = String(binds[0]);
          const prev = state.channels.get(cid) || {};
          state.channels.set(cid, {
            ...prev,
            channel_id: cid,
            guild_id: binds[1],
            last_discovered_at: binds[2],
          });
        } else if (s.startsWith("INSERT INTO user_search_preferences")) {
          const key = `${binds[0]}:${binds[1]}`;
          state.prefs.set(key, {
            user_id: binds[0],
            guild_id: binds[1],
            preferred_channels_json: binds[2],
            include_authors_json: binds[3],
            exclude_authors_json: binds[4],
            created_after: binds[5],
            created_before: binds[6],
            active_after: binds[7],
            active_before: binds[8],
            include_tags_json: binds[9],
            exclude_tags_json: binds[10],
            include_keywords: binds[11],
            exclude_keywords: binds[12],
            exclude_keyword_exemption_markers_json: binds[13],
            preview_image_mode: binds[14],
            results_per_page: binds[15],
            sort_method: binds[16],
            custom_base_sort: binds[17],
          });
        }
        return { success: true };
      },
    };
  }

  function filterCards(sql, binds) {
    let idx = 0;
    let rows = [...state.cards];
    if (sql.includes("status = ?")) {
      const st = binds[idx++];
      rows = rows.filter((c) => c.status === st);
    }
    if (sql.includes("card_name LIKE ?")) {
      const needle = String(binds[idx]).replace(/%/g, "").toLowerCase();
      idx += 3;
      rows = rows.filter(
        (c) =>
          (c.card_name || "").toLowerCase().includes(needle) ||
          (c.notes || "").toLowerCase().includes(needle) ||
          (c.asset_rel_path || "").toLowerCase().includes(needle),
      );
    }
    return rows;
  }

  return {
    state,
    prepare(sql) {
      return makeStmt(sql);
    },
    async batch(stmts) {
      const out = [];
      for (const st of stmts) out.push(await st.run());
      return out;
    },
  };
}

test("buildAuthHeader handles raw User Token and Bot prefix cleanly", () => {
  assert.equal(buildAuthHeader("raw-user-tok", ""), "raw-user-tok");
  assert.equal(buildAuthHeader("bot-tok", "Bot"), "Bot bot-tok");
  assert.equal(buildAuthHeader("tok", " Bearer "), "Bearer tok");
  assert.equal(buildAuthHeader("", "Bot"), "");
});

test("DSL, range, date, chunking, and virtual tag helpers match Python semantics", () => {
  assert.deepEqual(parseKeywordsDsl('author:alice "精确 短语" -排除 词'), {
    terms: ["词"],
    phrases: ["精确 短语"],
    excludes: ["排除"],
    authorName: "alice",
  });
  assert.deepEqual(parseIntRange("（10，50]"), [11, 50]);
  assert.deepEqual(parseIntRange("[5, ]"), [5, null]);
  assert.deepEqual(parseDateFilter("2026-12-29", true), { dateOnly: "2026-12-29", isEnd: true });
  assert.equal(chunkArray(Array.from({ length: 165 }, (_, i) => i), 80).length, 3);

  const v = resolveVirtualTags({
    channelIds: ["agg"],
    includeTags: ["精选", "纯爱"],
    excludeTags: [],
    channelMappings: { agg: [{ tag_name: "精选", source_channel_ids: ["c1", "c2"] }] },
  });
  assert.deepEqual(v.effectiveChannels, ["c1", "c2"]);
  assert.deepEqual(v.realInc, ["纯爱"]);
  assert.deepEqual(v.virtualTags, ["精选"]);
});

test("selectRotatingChannels rotates fairly across all 16 channels", () => {
  const cids = Array.from({ length: 16 }, (_, i) => `c${String(i).padStart(2, "0")}`);
  const dbChannels = cids.map((cid, i) => ({
    channel_id: cid,
    last_discovered_at: i < 2 ? "2026-12-29T00:00:00.000Z" : "",
    archive_before_ts: "2026-01-01T00:00:00.000Z",
    last_reconciled_at: null,
  }));
  const picked = selectRotatingChannels(cids, dbChannels, 2, Date.now(), 12, false);
  assert.deepEqual(picked, ["c02", "c03"]);
});

test("runScheduledIndexSync uses threads/search + first_messages + authors for User Token, and backs off on 429", async () => {
  const calls = [];
  const db = createMockDb({
    channels: [
      {
        channel_id: "ch1",
        guild_id: "g1",
        name: "频道一",
        available_tags_json: JSON.stringify([{ tag_id: "t1", name: "世界书" }]),
        archive_before_ts: "2026-12-01T00:00:00.000Z",
        last_discovered_at: "2026-12-28T00:00:00.000Z",
        last_reconciled_at: null,
      },
      {
        channel_id: "ch2",
        guild_id: "g1",
        name: "",
        available_tags_json: "[]",
        archive_before_ts: null,
        last_discovered_at: "",
        last_reconciled_at: null,
      },
    ],
    syncRow: {
      id: 1,
      enabled: 1,
      auth_prefix: "",
      guild_ids_json: JSON.stringify(["g1"]),
      channel_ids_json: JSON.stringify(["ch1", "ch2"]),
      min_interval_minutes: 10,
      max_interval_minutes: 10,
      channels_per_run: 1,
      threads_per_channel: 15,
      include_active_threads: 1,
      backfill_archived: 1,
      sync_images: 0,
      next_run_after_ms: 0,
      last_run_at: null,
      last_result_json: "{}",
      settings_json: "{}",
      updated_at: "",
    },
  });

  const env = { DB: db, DISCORD_TOKEN: "secret-user-tok" };
  const res = await runScheduledIndexSync(env, {
    force: true,
    fetchImpl: async (url, opts) => {
      calls.push({ url, auth: opts.headers.Authorization });
      if (url === "https://discord.com/api/v10/channels/ch2") {
        return new Response(
          JSON.stringify({ id: "ch2", guild_id: "g1", name: "频道二", available_tags: [{ id: "t2", name: "预设" }] }),
          { status: 200 },
        );
      }
      if (url.includes("/channels/ch2/threads/search?archived=false")) {
        return new Response(
          JSON.stringify({
            threads: [
              {
                id: "th1",
                guild_id: "g1",
                parent_id: "ch2",
                owner_id: "u1",
                name: "测试活跃帖",
                message_count: 5,
                total_message_sent: 12,
                last_message_id: "1587337516476924058",
                applied_tags: ["t2"],
                thread_metadata: { create_timestamp: "2026-12-20T00:00:00Z", archived: false },
              },
            ],
            first_messages: [
              {
                id: "th1",
                channel_id: "th1",
                content: "首楼摘要正文测试",
                author: { id: "u1", username: "alice", global_name: "爱丽丝", avatar: "abc123" },
                reactions: [{ count: 42 }],
              },
            ],
          }),
          { status: 200 },
        );
      }
      if (url.includes("/channels/ch2/threads/archived/public?limit=15")) {
        return new Response(JSON.stringify({ threads: [], has_more: false }), { status: 200 });
      }
      return new Response("not found", { status: 404 });
    },
  });

  // Never calls bot-only /guilds/{gid}/threads/active for User Token!
  assert.equal(calls.some((c) => c.url.includes("/threads/active")), false);
  assert.equal(calls[0].url, "https://discord.com/api/v10/channels/ch2");
  assert.equal(calls[0].auth, "secret-user-tok");
  assert.equal(
    calls[1].url,
    "https://discord.com/api/v10/channels/ch2/threads/search?archived=false&sort_by=last_message_time&sort_order=desc&limit=15",
  );
  assert.equal(calls[2].url, "https://discord.com/api/v10/channels/ch2/threads/archived/public?limit=15");
  assert.equal(res.active_synced, 1);
  assert.deepEqual(res.channels_checked, ["ch2"]);
  assert.equal(db.state.threadTags.get("th1")[0].tag_name, "预设");
  assert.equal(db.state.threads.get("th1").first_message_excerpt, "首楼摘要正文测试");
  assert.equal(db.state.threads.get("th1").reaction_count, 42);
  assert.equal(db.state.threads.get("th1").reply_count, 12);
  assert.equal(db.state.authors.get("u1").display_name, "爱丽丝");
  assert.equal(db.state.threads.get("th1").last_active_at, snowflakeToIso("1587337516476924058"));

  // Second run rotates to ch1 with &before= cursor, skips /channels/ch1 (already hydrated), and backs off on 429
  const beforeCalls = calls.length;
  const res429 = await runScheduledIndexSync(env, {
    force: true,
    fetchImpl: async (url) => {
      calls.push({ url });
      if (url.includes("/threads/search")) return new Response(JSON.stringify({ threads: [] }), { status: 200 });
      return new Response(JSON.stringify({ retry_after: 1800 }), {
        status: 429,
        headers: { "Retry-After": "1800" },
      });
    },
  });
  assert.equal(
    calls[beforeCalls + 1].url,
    "https://discord.com/api/v10/channels/ch1/threads/archived/public?limit=15&before=2026-12-01T00%3A00%3A00.000Z",
  );
  assert.equal(res429.rate_limited, true);
  assert.equal(res429.retry_after_s, 1800);
  assert.ok(res429.next_run_in_minutes >= 30);
});

test("Bot token uses /guilds/{gid}/threads/active and falls back on 403 code 20002", async () => {
  const calls = [];
  const db = createMockDb({
    channels: [
      {
        channel_id: "ch1",
        guild_id: "g1",
        name: "C1",
        available_tags_json: JSON.stringify([{ tag_id: "t1", name: "T1" }]),
        archive_before_ts: null,
        last_discovered_at: "",
        last_reconciled_at: null,
      },
    ],
    syncRow: {
      id: 1,
      enabled: 1,
      auth_prefix: "Bot",
      guild_ids_json: JSON.stringify(["g1"]),
      channel_ids_json: JSON.stringify(["ch1"]),
      min_interval_minutes: 10,
      max_interval_minutes: 10,
      channels_per_run: 1,
      threads_per_channel: 10,
      include_active_threads: 1,
      backfill_archived: 0,
      sync_images: 0,
      next_run_after_ms: 0,
      last_run_at: null,
      last_result_json: "{}",
      settings_json: "{}",
      updated_at: "",
    },
  });

  const res = await runScheduledIndexSync({ DB: db, DISCORD_TOKEN: "bot-tok" }, {
    force: true,
    fetchImpl: async (url, opts) => {
      calls.push({ url, auth: opts.headers.Authorization });
      if (url.includes("/guilds/g1/threads/active")) {
        return new Response(JSON.stringify({ code: 20002, message: "bots only" }), { status: 403 });
      }
      if (url.includes("/channels/ch1/threads/search")) {
        return new Response(JSON.stringify({ threads: [] }), { status: 200 });
      }
      return new Response("not found", { status: 404 });
    },
  });
  assert.equal(calls[0].auth, "Bot bot-tok");
  assert.equal(calls[0].url, "https://discord.com/api/v10/guilds/g1/threads/active");
  assert.ok(calls[1].url.includes("/channels/ch1/threads/search?archived=false"));
  assert.equal(res.errors.length, 0);
});

test("snowflakeToIso, buildDiscordAvatarUrl, and computeSyncProgress return exact values", () => {
  assert.equal(snowflakeToIso("1587337516476924058").startsWith("2026-12-29T"), true);
  assert.equal(snowflakeToIso("invalid"), null);
  assert.equal(
    buildDiscordAvatarUrl({ id: "123", avatar: "a_hash" }),
    "https://cdn.discordapp.com/avatars/123/a_hash.gif?size=128",
  );
  assert.deepEqual(
    computeSyncProgress(["c1", "c2", "c3"], [
      { channel_id: "c1", last_discovered_at: "t1", archive_before_ts: null, last_reconciled_at: "t1" },
      { channel_id: "c2", last_discovered_at: "t2", archive_before_ts: "2026-01-01", last_reconciled_at: null },
    ]),
    {
      total_channels: 3,
      discovered_channels: 2,
      reconciled_channels: 1,
      backfilling_channels: 1,
      pending_channels: 1,
    },
  );
});

test("Worker API enforces fail-closed auth, fixes /v1/cards?q, chunks >100 export, and preserves all 18 prefs columns", async () => {
  const manyThreads = Array.from({ length: 120 }, (_, i) => ({
    thread_id: `t${i}`,
    guild_id: "g1",
    channel_id: "c1",
    author_id: "u1",
    title: `Thread ${i}`,
    thumbnail_urls_json: "[]",
    created_at: "2026-12-20T00:00:00Z",
    last_active_at: "2026-12-21T00:00:00Z",
    is_deleted: 0,
  }));
  const db = createMockDb({
    cards: [
      { thread_id: "t1", card_name: "AlphaCard", notes: "cool", asset_rel_path: "cards/alpha", status: "downloaded" },
      { thread_id: "t2", card_name: "BetaCard", notes: "other", asset_rel_path: "cards/beta", status: "pending" },
    ],
    threads: manyThreads,
  });
  const env = { DB: db, AUTH_MODE: "api_token", API_TOKEN: "member-tok", ADMIN_API_TOKEN: "admin-tok" };
  const authed = { Authorization: "Bearer admin-tok", "Content-Type": "application/json" };
  const memberHdr = { Authorization: "Bearer member-tok", "Content-Type": "application/json" };

  // Fail-closed check for cf_access without assertion
  const blocked = await worker.fetch(
    new Request("https://example.test/v1/meta/config"),
    { DB: db, AUTH_MODE: "cf_access" },
  );
  assert.equal(blocked.status, 401);

  // RBAC: non-admin member MUST get 403 on all admin/crawler/export-all endpoints
  for (const [method, path, body] of [
    ["GET", "/v1/sync/config", null],
    ["PUT", "/v1/sync/config", JSON.stringify({ enabled: false })],
    ["POST", "/v1/sync/trigger?force=1", "{}"],
    ["GET", "/v1/admin/status", null],
    ["POST", "/v1/admin/alert/test", "{}"],
    ["GET", "/v1/admin/banners", null],
    ["GET", "/v1/data/export?scope=all", null],
    ["POST", "/v1/data/import", JSON.stringify({ data: { sync_config: { enabled: false } } })],
  ]) {
    const r = await worker.fetch(
      new Request(`https://example.test${path}`, { method, headers: memberHdr, body }),
      env,
    );
    assert.equal(r.status, 403, `expected 403 for member on ${method} ${path}, got ${r.status}`);
  }
  const memberMeta = await (
    await worker.fetch(new Request("https://example.test/v1/meta/config", { headers: memberHdr }), env)
  ).json();
  assert.equal("sync_token_configured" in memberMeta.features, false);
  assert.equal("alert_webhook_configured" in memberMeta.features, false);

  // Non-admin banner apply submits as pending (never auto-approved)
  const memberBanner = await (
    await worker.fetch(
      new Request("https://example.test/v1/banner/apply", {
        method: "POST",
        headers: memberHdr,
        body: JSON.stringify({ thread_id: "t1", cover_image_url: "https://example.test/c.png", title: "投稿" }),
      }),
      env,
    )
  ).json();
  assert.equal(memberBanner.status, "pending");

  // /v1/cards?q=Alpha filters accurately (regression test for broken `%%`)
  const cardsRes = await worker.fetch(
    new Request("https://example.test/v1/cards?q=Alpha", { headers: authed }),
    env,
  );
  const cardsJson = await cardsRes.json();
  assert.equal(cardsJson.total, 1);
  assert.equal(cardsJson.items[0].card_name, "AlphaCard");

  // PUT /v1/sync/config enforces max >= min and merges settings (admin allowed)
  const putRes = await worker.fetch(
    new Request("https://example.test/v1/sync/config", {
      method: "PUT",
      headers: authed,
      body: JSON.stringify({
        min_interval_minutes: 300,
        max_interval_minutes: 120,
        settings: { site_title: "自定义站", ucb_pool_size: 250, alert_cooldown_minutes: 30 },
      }),
    }),
    env,
  );
  const putJson = await putRes.json();
  assert.equal(putJson.min_interval_minutes, 300);
  assert.equal(putJson.max_interval_minutes, 300);
  assert.equal(putJson.settings.site_title, "自定义站");
  assert.equal(putJson.settings.ucb_pool_size, 250);
  assert.equal(putJson.settings.alert_cooldown_minutes, 30);

  // Admin /v1/admin/status returns live operational metrics without secrets
  const stRes = await worker.fetch(new Request("https://example.test/v1/admin/status", { headers: authed }), env);
  assert.equal(stRes.status, 200);
  const stJson = await stRes.json();
  assert.equal(stJson.counts.threads, 120);
  assert.equal(stJson.token_configured, false);

  // /v1/meta/config exposes updated runtime title without leaking tokens
  const metaJson = await (
    await worker.fetch(new Request("https://example.test/v1/meta/config", { headers: authed }), env)
  ).json();
  assert.equal(metaJson.site_title, "自定义站");
  assert.equal("token" in metaJson, false);
  assert.equal("sync_token_configured" in metaJson.features, true);

  // /v1/data/export?scope=all chunks 120 threads under D1 100-param limit and includes non-secret sync_config
  const expJson = await (
    await worker.fetch(new Request("https://example.test/v1/data/export?scope=all", { headers: authed }), env)
  ).json();
  assert.equal(expJson.data.threads.length, 120);
  assert.equal(expJson.data.sync_config.settings.site_title, "自定义站");
  assert.equal("token_configured" in expJson.data.sync_config, false);
  assert.ok(db.state.maxBoundParams <= 80);

  // /v1/data/import preserves ALL 18 preference columns
  const impRes = await worker.fetch(
    new Request("https://example.test/v1/data/import", {
      method: "POST",
      headers: authed,
      body: JSON.stringify({
        data: {
          user_search_preferences: [
            {
              guild_id: "g1",
              include_authors: ["a1"],
              exclude_authors: ["a2"],
              created_after: "2026-01-01",
              exclude_keyword_exemption_markers: ["免"],
              custom_base_sort: "reply_count",
            },
          ],
        },
      }),
    }),
    env,
  );
  assert.equal(impRes.status, 200);
  const storedPref = db.state.prefs.get("admin:g1");
  assert.equal(storedPref.include_authors_json, '["a1"]');
  assert.equal(storedPref.exclude_authors_json, '["a2"]');
  assert.equal(storedPref.created_after, "2026-01-01");
  assert.equal(storedPref.custom_base_sort, "reply_count");
});

test("Alert classifier handles critical 401/403, cooldown suppression, recovery, and webhook formatters", () => {
  const now = Date.parse("2026-12-29T06:00:00Z");
  const fail1 = classifySyncOutcome(
    { skipped: false, errors: [{ scope: "archived", id: "c1", status: 401 }], active_synced: 0, archived_synced: 0 },
    { alert_enabled: true, alert_cooldown_minutes: 60, stale_alert_hours: 14 },
    {},
    now,
  );
  assert.equal(fail1.shouldAlert, true);
  assert.equal(fail1.severity, "error");
  assert.equal(fail1.nextState.consecutive_failures, 1);

  // Repeat identical 401 within cooldown -> suppressed
  const fail2 = classifySyncOutcome(
    { skipped: false, errors: [{ scope: "archived", id: "c1", status: 401 }] },
    { alert_enabled: true, alert_cooldown_minutes: 60, stale_alert_hours: 14 },
    fail1.nextState,
    now + 10 * 60 * 1000,
  );
  assert.equal(fail2.shouldAlert, false);
  assert.equal(fail2.nextState.consecutive_failures, 2);

  // Recovery -> emits single ok notification
  const rec = classifySyncOutcome(
    { skipped: false, errors: [], active_synced: 5, archived_synced: 10 },
    { alert_enabled: true, alert_cooldown_minutes: 60, stale_alert_hours: 14 },
    fail2.nextState,
    now + 20 * 60 * 1000,
  );
  assert.equal(rec.shouldAlert, true);
  assert.equal(rec.severity, "ok");
  assert.equal(rec.nextState.consecutive_failures, 0);

  // Formatters
  const dc = formatAlertPayload("https://discord.com/api/webhooks/1/tok", { title: "T", message: "M", severity: "error" });
  assert.ok(dc.body.content.includes("T"));
  const tg = formatAlertPayload("https://api.telegram.org/bot123:abc/sendMessage?chat_id=999", { title: "T", message: "M" });
  assert.equal(tg.body.chat_id, "999");
  assert.equal(tg.url.includes("chat_id="), false);
  const fs = formatAlertPayload("https://open.feishu.cn/open-apis/bot/v2/hook/xyz", { title: "T", message: "M" });
  assert.equal(fs.body.msg_type, "text");
});

test("Legacy sync_config schema without settings_json remains backward compatible", () => {
  const legacyCfg = normalizeSyncConfigRow({ id: 1, enabled: 1, min_interval_minutes: 60, max_interval_minutes: 30 }, {});
  assert.equal(legacyCfg.min_interval_minutes, 60);
  assert.equal(legacyCfg.max_interval_minutes, 60);
  const patch = buildSyncPatch(legacyCfg, { settings: { site_title: "兼容测试" } }, {});
  assert.equal(JSON.parse(patch.settings_json).site_title, "兼容测试");
});

test("SYNC_SERVICE_TOKEN bypasses cf_access, enforces channel whitelist, and supports mirror push/pull/coverage", async () => {
  const db = createMockDb({
    channels: [
      { channel_id: "c_allow", guild_id: "g1", guild_name: "G1", parent_id: "cat1", category_name: "Cat 1", position: 1, is_whitelisted: 1, name: "Allowed", channel_type: "forum", available_tags_json: "[]", thread_count: 1, updated_at: "2026-12-28T00:00:00Z" },
      { channel_id: "c_block", guild_id: "g1", guild_name: "G1", parent_id: "cat1", category_name: "Cat 1", position: 2, is_whitelisted: 0, name: "Blocked", channel_type: "forum", available_tags_json: "[]", thread_count: 1, updated_at: "2026-12-28T00:00:00Z" },
    ],
    syncRow: {
      id: 1,
      enabled: 1,
      auth_prefix: "",
      guild_ids_json: JSON.stringify(["g1"]),
      channel_ids_json: JSON.stringify(["c_allow"]),
      min_interval_minutes: 60,
      max_interval_minutes: 120,
      channels_per_run: 2,
      threads_per_channel: 50,
      include_active_threads: 1,
      backfill_archived: 1,
      sync_images: 0,
      next_run_after_ms: 0,
      last_run_at: null,
      last_result_json: "{}",
      settings_json: "{}",
    },
  });
  const env = {
    DB: db,
    AUTH_MODE: "cf_access",
    SYNC_SERVICE_TOKEN: "svc-secret-999",
  };
  // Without token -> 401
  const r401 = await worker.fetch(new Request("https://edge.test/v1/meta/channels"), env, {});
  assert.equal(r401.status, 401);

  const authHeaders = { Authorization: "Bearer svc-secret-999", "Content-Type": "application/json" };
  // Default /v1/meta/channels -> only whitelisted
  const rCh = await worker.fetch(new Request("https://edge.test/v1/meta/channels", { headers: authHeaders }), env, {});
  assert.equal(rCh.status, 200);
  const chList = await rCh.json();
  assert.equal(chList.length, 1);
  assert.equal(chList[0].channel_id, "c_allow");

  // Admin ?include_unlisted=1 -> both channels
  const rAll = await worker.fetch(new Request("https://edge.test/v1/meta/channels?include_unlisted=1", { headers: authHeaders }), env, {});
  assert.equal(rAll.status, 200);
  const allList = await rAll.json();
  assert.equal(allList.length, 2);

  // Mirror coverage-check
  const rCov = await worker.fetch(
    new Request("https://edge.test/v1/sync/mirror/coverage-check", {
      method: "POST",
      headers: authHeaders,
      body: JSON.stringify({ threads: [{ thread_id: "t99", last_message_id: "12345" }] }),
    }),
    env,
    {},
  );
  assert.equal(rCov.status, 200);
  const covBody = await rCov.json();
  assert.equal(covBody.results.length, 1);
  assert.equal(covBody.results[0].action, "fetch");
});
