-- Canonical Cloudflare D1 SQLite schema matching contracts/schema.logical.json
CREATE TABLE IF NOT EXISTS channels (
    channel_id TEXT PRIMARY KEY,
    guild_id TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'forum',
    available_tags_json TEXT NOT NULL DEFAULT '[]',
    active_cursor TEXT,
    archive_before_ts TEXT,
    last_discovered_at TEXT,
    last_reconciled_at TEXT
);

CREATE TABLE IF NOT EXISTS authors (
    author_id TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    global_name TEXT,
    display_name TEXT NOT NULL DEFAULT '',
    avatar_url TEXT,
    is_negative_cached INTEGER NOT NULL DEFAULT 0,
    fetched_at TEXT NOT NULL,
    expires_at TEXT
);

CREATE TABLE IF NOT EXISTS threads (
    thread_id TEXT PRIMARY KEY,
    guild_id TEXT NOT NULL DEFAULT '',
    channel_id TEXT NOT NULL DEFAULT '',
    author_id TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    first_message_content TEXT NOT NULL DEFAULT '',
    first_message_excerpt TEXT NOT NULL DEFAULT '',
    created_at TEXT,
    last_active_at TEXT,
    archived_at TEXT,
    is_archived INTEGER NOT NULL DEFAULT 0,
    reaction_count INTEGER NOT NULL DEFAULT 0,
    reply_count INTEGER NOT NULL DEFAULT 0,
    latest_update_at TEXT,
    latest_update_link TEXT,
    display_count INTEGER NOT NULL DEFAULT 0,
    collection_count INTEGER NOT NULL DEFAULT 0,
    thumbnail_urls_json TEXT NOT NULL DEFAULT '[]',
    cover_key TEXT,
    cover_status TEXT NOT NULL DEFAULT 'none',
    source_url_expires_at TEXT,
    has_card INTEGER NOT NULL DEFAULT 0,
    card_meta_json TEXT NOT NULL DEFAULT '{}',
    is_rebuild INTEGER NOT NULL DEFAULT 0,
    rebuild_status TEXT NOT NULL DEFAULT 'normal',
    title_tokens TEXT NOT NULL DEFAULT '',
    excerpt_tokens TEXT NOT NULL DEFAULT '',
    primary_source TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL DEFAULT '',
    change_seq INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT '',
    is_deleted INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_d1_threads_channel ON threads(channel_id);
CREATE INDEX IF NOT EXISTS idx_d1_threads_active ON threads(last_active_at);
CREATE INDEX IF NOT EXISTS idx_d1_threads_created ON threads(created_at);
CREATE INDEX IF NOT EXISTS idx_d1_threads_reaction ON threads(reaction_count);
CREATE INDEX IF NOT EXISTS idx_d1_threads_deleted ON threads(is_deleted);

CREATE TABLE IF NOT EXISTS thread_tags (
    thread_id TEXT NOT NULL,
    tag_id TEXT NOT NULL,
    tag_name TEXT NOT NULL,
    PRIMARY KEY (thread_id, tag_id)
);
CREATE INDEX IF NOT EXISTS idx_d1_tt_name ON thread_tags(tag_name);

CREATE VIRTUAL TABLE IF NOT EXISTS thread_fts USING fts5(
    title_tokens,
    excerpt_tokens,
    content='threads',
    content_rowid='rowid',
    tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS d1_threads_fts_ai AFTER INSERT ON threads BEGIN
    INSERT INTO thread_fts(rowid, title_tokens, excerpt_tokens)
    VALUES (new.rowid, new.title_tokens, new.excerpt_tokens);
END;

CREATE TRIGGER IF NOT EXISTS d1_threads_fts_ad AFTER DELETE ON threads BEGIN
    INSERT INTO thread_fts(thread_fts, rowid, title_tokens, excerpt_tokens)
    VALUES ('delete', old.rowid, old.title_tokens, old.excerpt_tokens);
END;

CREATE TRIGGER IF NOT EXISTS d1_threads_fts_au AFTER UPDATE ON threads
WHEN new.title_tokens IS NOT old.title_tokens OR new.excerpt_tokens IS NOT old.excerpt_tokens
BEGIN
    INSERT INTO thread_fts(thread_fts, rowid, title_tokens, excerpt_tokens)
    VALUES ('delete', old.rowid, old.title_tokens, old.excerpt_tokens);
    INSERT INTO thread_fts(rowid, title_tokens, excerpt_tokens)
    VALUES (new.rowid, new.title_tokens, new.excerpt_tokens);
END;

-- Personal & community tables (original Odysseia-Forum v1 + backup v2 compatible)
CREATE TABLE IF NOT EXISTS booklists (
    booklist_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT,
    cover_image_url TEXT,
    is_public INTEGER NOT NULL DEFAULT 0,
    display_type INTEGER NOT NULL DEFAULT 1,
    item_count INTEGER NOT NULL DEFAULT 0,
    collection_count INTEGER NOT NULL DEFAULT 0,
    view_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_d1_booklists_owner ON booklists(owner_id);
CREATE INDEX IF NOT EXISTS idx_d1_booklists_public ON booklists(is_public);

CREATE TABLE IF NOT EXISTS booklist_items (
    item_id TEXT PRIMARY KEY,
    booklist_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    comment TEXT,
    display_order INTEGER NOT NULL DEFAULT 0,
    added_at TEXT NOT NULL,
    UNIQUE(booklist_id, thread_id)
);
CREATE INDEX IF NOT EXISTS idx_d1_bi_bl ON booklist_items(booklist_id);
CREATE INDEX IF NOT EXISTS idx_d1_bi_thread ON booklist_items(thread_id);

CREATE TABLE IF NOT EXISTS user_collections (
    user_id TEXT NOT NULL,
    target_type INTEGER NOT NULL,
    target_id TEXT NOT NULL,
    note TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, target_type, target_id)
);
CREATE INDEX IF NOT EXISTS idx_d1_uc_user ON user_collections(user_id, target_type);

CREATE TABLE IF NOT EXISTS thread_follows (
    user_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    followed_at TEXT NOT NULL,
    last_viewed_at TEXT,
    PRIMARY KEY (user_id, thread_id)
);
CREATE INDEX IF NOT EXISTS idx_d1_tf_user ON thread_follows(user_id);

CREATE TABLE IF NOT EXISTS user_search_preferences (
    user_id TEXT NOT NULL,
    guild_id TEXT NOT NULL DEFAULT '0',
    preferred_channels_json TEXT NOT NULL DEFAULT '[]',
    include_authors_json TEXT NOT NULL DEFAULT '[]',
    exclude_authors_json TEXT NOT NULL DEFAULT '[]',
    created_after TEXT,
    created_before TEXT,
    active_after TEXT,
    active_before TEXT,
    include_tags_json TEXT NOT NULL DEFAULT '[]',
    exclude_tags_json TEXT NOT NULL DEFAULT '[]',
    include_keywords TEXT NOT NULL DEFAULT '',
    exclude_keywords TEXT NOT NULL DEFAULT '',
    exclude_keyword_exemption_markers_json TEXT NOT NULL DEFAULT '["禁","🈲"]',
    preview_image_mode TEXT NOT NULL DEFAULT 'thumbnail',
    results_per_page INTEGER NOT NULL DEFAULT 20,
    sort_method TEXT NOT NULL DEFAULT 'comprehensive',
    custom_base_sort TEXT NOT NULL DEFAULT 'comprehensive',
    PRIMARY KEY (user_id, guild_id)
);

CREATE TABLE IF NOT EXISTS user_update_preferences (
    user_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    auto_sync INTEGER NOT NULL DEFAULT 0,
    no_remind INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, thread_id)
);

CREATE TABLE IF NOT EXISTS banner_items (
    banner_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    cover_image_url TEXT NOT NULL,
    target_scope TEXT NOT NULL DEFAULT 'global',
    applicant_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'approved',
    display_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_d1_banner_scope ON banner_items(target_scope, status);

-- Lightweight cloud metadata/archive index tables (full 1.55M messages stay local + Drive backup)
CREATE TABLE IF NOT EXISTS thread_pins (
    thread_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    ts_ms INTEGER NOT NULL DEFAULT 0,
    author_name TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    fetched_ms INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (thread_id, message_id)
);
CREATE INDEX IF NOT EXISTS idx_d1_tp_thread ON thread_pins(thread_id);

CREATE TABLE IF NOT EXISTS cards (
    thread_id TEXT PRIMARY KEY,
    folder TEXT NOT NULL DEFAULT '',
    asset_rel_path TEXT NOT NULL DEFAULT '',
    card_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    png_path TEXT NOT NULL DEFAULT '',
    json_path TEXT NOT NULL DEFAULT '',
    json_bytes INTEGER NOT NULL DEFAULT 0,
    download_cmd TEXT NOT NULL DEFAULT '',
    passwords TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    updated_ms INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_d1_cards_status ON cards(status);

CREATE TABLE IF NOT EXISTS card_versions (
    thread_id TEXT NOT NULL,
    version_key TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    filename TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    sha256 TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    is_latest INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'known',
    saved_path TEXT NOT NULL DEFAULT '',
    fetched_ms INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (thread_id, version_key)
);
CREATE INDEX IF NOT EXISTS idx_d1_cv_thread ON card_versions(thread_id, is_latest);

CREATE TABLE IF NOT EXISTS reviews (
    thread_id TEXT PRIMARY KEY,
    lane TEXT NOT NULL DEFAULT '',
    rank_score REAL NOT NULL DEFAULT 0,
    verdict TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    obtain TEXT NOT NULL DEFAULT '',
    obtain_note TEXT NOT NULL DEFAULT '',
    fit_original INTEGER NOT NULL DEFAULT 0,
    fit_nsfw INTEGER NOT NULL DEFAULT 0,
    fit_malelead INTEGER NOT NULL DEFAULT 0,
    fit_harem INTEGER NOT NULL DEFAULT 0,
    fit_score INTEGER NOT NULL DEFAULT 0,
    has_worldbook INTEGER NOT NULL DEFAULT 0,
    has_greeting INTEGER NOT NULL DEFAULT 0,
    has_frontend INTEGER NOT NULL DEFAULT 0,
    has_art INTEGER NOT NULL DEFAULT 0,
    substance INTEGER NOT NULL DEFAULT 0,
    floors_seen INTEGER NOT NULL DEFAULT 0,
    floors_total INTEGER NOT NULL DEFAULT 0,
    evidence TEXT NOT NULL DEFAULT '',
    report_path TEXT NOT NULL DEFAULT '',
    updated_ms INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_d1_reviews_lane ON reviews(lane, verdict, rank_score DESC);

CREATE TABLE IF NOT EXISTS shortlist (
    lane TEXT NOT NULL,
    rank INTEGER NOT NULL DEFAULT 0,
    thread_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    verdict TEXT NOT NULL DEFAULT '',
    score REAL NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    updated_ms INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (lane, thread_id)
);

CREATE TABLE IF NOT EXISTS sync_config (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    enabled INTEGER NOT NULL DEFAULT 1,
    auth_prefix TEXT NOT NULL DEFAULT '',
    guild_ids_json TEXT NOT NULL DEFAULT '[]',
    channel_ids_json TEXT NOT NULL DEFAULT '[]',
    min_interval_minutes INTEGER NOT NULL DEFAULT 180,
    max_interval_minutes INTEGER NOT NULL DEFAULT 420,
    channels_per_run INTEGER NOT NULL DEFAULT 2,
    threads_per_channel INTEGER NOT NULL DEFAULT 25,
    include_active_threads INTEGER NOT NULL DEFAULT 1,
    backfill_archived INTEGER NOT NULL DEFAULT 1,
    sync_images INTEGER NOT NULL DEFAULT 0,
    next_run_after_ms INTEGER NOT NULL DEFAULT 0,
    last_run_at TEXT,
    last_result_json TEXT NOT NULL DEFAULT '{}',
    settings_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL DEFAULT ''
);
INSERT OR IGNORE INTO sync_config (id) VALUES (1);
