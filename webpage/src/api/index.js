import { API_BASE } from '../config'

let authToken = localStorage.getItem('auth_token') || ''
let onUnauthorized = null

export function setToken(token) {
  authToken = token || ''
  if (authToken) {
    localStorage.setItem('auth_token', authToken)
  } else {
    localStorage.removeItem('auth_token')
  }
}

export function getToken() {
  return authToken
}

export function setUnauthorizedHandler(handler) {
  onUnauthorized = handler
}

export async function fetchAPI(endpoint, method = 'GET', body = null, signal = null) {
  const headers = { 'Content-Type': 'application/json' }
  if (authToken) headers['Authorization'] = `Bearer ${authToken}`

  try {
    const opts = { method, headers, credentials: 'include' }
    if (body !== null && body !== undefined) opts.body = JSON.stringify(body)
    if (signal) opts.signal = signal

    const r = await fetch(`${API_BASE}${endpoint}`, opts)
    if (r.status === 401) {
      onUnauthorized?.()
      return null
    }
    if (r.status === 204 || r.status === 404) return null
    if (!r.ok) throw new Error(String(r.status))
    return await r.json()
  } catch (e) {
    if (e.name === 'AbortError') return null
    return null
  }
}

export async function checkAuth() {
  const principal = await fetchAPI('/auth/me', 'GET')
  if (!principal) return { loggedIn: false, user: null }
  return {
    loggedIn: true,
    user: {
      id: principal.subject,
      name: principal.display_name || principal.subject,
      global_name: principal.display_name || principal.subject,
      provider: principal.provider,
      roles: Array.isArray(principal.roles) ? principal.roles : [],
    },
  }
}

export async function getRuntimeConfig() {
  return fetchAPI('/meta/config', 'GET')
}

export async function getGuilds() {
  return fetchAPI('/meta/guilds', 'GET')
}

export async function getChannels(guildId = '', includeUnlisted = false) {
  const params = new URLSearchParams()
  if (guildId) params.set('guild_id', String(guildId))
  if (includeUnlisted) params.set('include_unlisted', '1')
  const q = params.toString() ? `?${params.toString()}` : ''
  return fetchAPI(`/meta/channels${q}`, 'GET')
}

export async function syncGuildChannels() {
  return fetchAPI('/admin/channels/sync', 'POST', {})
}

export async function getRecordTypes(category = '') {
  const q = category ? `?category=${encodeURIComponent(category)}` : ''
  return fetchAPI(`/admin/record-types${q}`, 'GET')
}

export async function getCrawlEvents(limit = 50, typeCode = '') {
  const params = new URLSearchParams({ limit: String(limit) })
  if (typeCode) params.set('type_code', typeCode)
  return fetchAPI(`/admin/crawl-events?${params.toString()}`, 'GET')
}

export async function getTags(channelId = '', limit = 200) {
  const params = new URLSearchParams({ limit: String(limit) })
  if (channelId) params.set('channel_id', String(channelId))
  return fetchAPI(`/meta/tags?${params.toString()}`, 'GET')
}

export async function getSyncConfig() {
  return fetchAPI('/sync/config', 'GET')
}

export async function saveSyncConfig(payload) {
  return fetchAPI('/sync/config', 'PUT', payload)
}

export async function triggerSync(force = true) {
  return fetchAPI(`/sync/trigger?force=${force ? '1' : '0'}`, 'POST', {})
}

export async function getAdminStatus() {
  return fetchAPI('/admin/status', 'GET')
}

export async function testAlertWebhook() {
  return fetchAPI('/admin/alert/test', 'POST', {})
}

export async function getAdminBanners(status = '') {
  const q = status ? `?status=${encodeURIComponent(status)}` : ''
  return fetchAPI(`/admin/banners${q}`, 'GET')
}

export async function moderateBanner(bannerId, status) {
  return fetchAPI(`/admin/banners/${encodeURIComponent(String(bannerId))}`, 'PATCH', { status })
}

export async function deleteAdminBanner(bannerId) {
  return fetchAPI(`/admin/banners/${encodeURIComponent(String(bannerId))}`, 'DELETE')
}

export async function getArchiveSummary() {
  return fetchAPI('/archive/summary', 'GET')
}

export async function getThreadArchive(threadId) {
  return fetchAPI(`/threads/${encodeURIComponent(String(threadId))}/archive`, 'GET')
}

export async function searchPosts(params, signal) {
  return fetchAPI('/search', 'POST', params, signal)
}

export async function getThreadDetail(threadId) {
  return fetchAPI(`/threads/${encodeURIComponent(String(threadId))}`, 'GET')
}

export async function fetchImages(items) {
  return fetchAPI('/media/refresh', 'POST', { items })
}

// Follows
export async function getFollows(limit = 1000, offset = 0) {
  return fetchAPI(`/follows?limit=${limit}&offset=${offset}`, 'GET')
}
export async function getUnreadCount() {
  return fetchAPI('/follows/unread', 'GET')
}
export async function addFollow(threadId) {
  return fetchAPI('/follows', 'POST', { thread_id: String(threadId) })
}
export async function markFollowsViewed() {
  return fetchAPI('/follows/mark-viewed', 'POST', {})
}
export async function removeFollow(threadId) {
  return fetchAPI(`/follows/${encodeURIComponent(String(threadId))}`, 'DELETE')
}

// Collections (1=thread, 2=booklist)
export async function getCollections(targetType = null) {
  const q = targetType ? `?target_type=${targetType}` : ''
  return fetchAPI(`/collections${q}`, 'GET')
}
export async function upsertCollection(targetType, targetId, note = null) {
  return fetchAPI('/collections', 'POST', { target_type: targetType, target_id: String(targetId), note })
}
export async function removeCollection(targetType, targetId) {
  return fetchAPI(`/collections/${targetType}/${encodeURIComponent(String(targetId))}`, 'DELETE')
}

// Booklists
export async function listMyBooklists(keywords = '') {
  const q = keywords ? `?keywords=${encodeURIComponent(keywords)}` : ''
  return fetchAPI(`/booklist/list/my${q}`, 'GET')
}
export async function listPublicBooklists(keywords = '', collectedOnly = false) {
  const params = new URLSearchParams()
  if (keywords) params.set('keywords', keywords)
  if (collectedOnly) params.set('search_by_collect', 'true')
  const q = params.toString() ? `?${params}` : ''
  return fetchAPI(`/booklist/list/page${q}`, 'GET')
}
export async function createBooklist(payload) {
  return fetchAPI('/booklist/save', 'POST', payload)
}
export async function updateBooklist(booklistId, payload) {
  return fetchAPI(`/booklist/update/${encodeURIComponent(String(booklistId))}`, 'PUT', payload)
}
export async function deleteBooklist(booklistId) {
  return fetchAPI(`/booklist/delete/${encodeURIComponent(String(booklistId))}`, 'DELETE')
}
export async function getBooklistItems(booklistId, limit = 100, offset = 0) {
  return fetchAPI(`/booklist/item/page/${encodeURIComponent(String(booklistId))}?limit=${limit}&offset=${offset}`, 'GET')
}
export async function addBooklistItems(booklistId, items) {
  return fetchAPI(`/booklist/item/save/${encodeURIComponent(String(booklistId))}`, 'POST', { items })
}
export async function updateBooklistItem(itemId, payload) {
  return fetchAPI(`/booklist/item/update/${encodeURIComponent(String(itemId))}`, 'PATCH', payload)
}
export async function removeBooklistItems(booklistId, threadIds) {
  return fetchAPI(`/booklist/item/delete/${encodeURIComponent(String(booklistId))}`, 'DELETE', { thread_ids: threadIds.map(String) })
}

// Preferences
export async function getPreferences(guildId = '0') {
  return fetchAPI(`/preferences?guild_id=${encodeURIComponent(guildId)}`, 'GET')
}
export async function savePreferences(payload, guildId = '0') {
  return fetchAPI(`/preferences?guild_id=${encodeURIComponent(guildId)}`, 'PUT', payload)
}

// Banners
export async function getBanners(scope = '') {
  const q = scope ? `?scope=${encodeURIComponent(scope)}` : ''
  return fetchAPI(`/banner/list${q}`, 'GET')
}
export async function submitBannerApplication(payload) {
  return fetchAPI('/banner/apply', 'POST', payload)
}

// Full-Site Data Export / Import
export async function exportSiteData(scope = 'personal') {
  return fetchAPI(`/data/export?scope=${encodeURIComponent(scope)}`, 'GET')
}
export async function importSiteData(payload, mode = 'merge', remapOwner = true) {
  return fetchAPI(`/data/import?mode=${encodeURIComponent(mode)}&remap_owner=${remapOwner ? 'true' : 'false'}`, 'POST', payload)
}
