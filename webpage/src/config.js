// Dynamic runtime config driven by Vite env vars (zero hardcoded guild/channel IDs).
export const API_BASE = (import.meta.env.VITE_API_BASE || '/v1').replace(/\/+$/, '')
export const AUTH_MODE = import.meta.env.VITE_AUTH_MODE || 'api_token' // cf_access | api_token | discord_oauth_cached
export const SITE_TITLE = import.meta.env.VITE_SITE_TITLE || 'Odysseia 索引站'
export const OAUTH_LOGIN_URL = import.meta.env.VITE_OAUTH_LOGIN_URL || `${API_BASE}/auth/login`
export const OAUTH_LOGOUT_URL = import.meta.env.VITE_OAUTH_LOGOUT_URL || `${API_BASE}/auth/logout`

// Kept as empty defaults for compatibility with helper utilities that fall back to post.guild_id.
export const GUILD_ID = ''
export const CHANNEL_CATEGORIES = []
export const CHANNELS = {}
