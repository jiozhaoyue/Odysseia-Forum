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
    if (body) opts.body = JSON.stringify(body)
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
    },
  }
}

export async function getChannels() {
  return fetchAPI('/meta/channels', 'GET')
}

export async function getTags(channelId = '', limit = 200) {
  const params = new URLSearchParams({ limit: String(limit) })
  if (channelId) params.set('channel_id', String(channelId))
  return fetchAPI(`/meta/tags?${params.toString()}`, 'GET')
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

// Optional community endpoints (graceful empty defaults on headless index deployments).
export async function getFollows() {
  return { threads: [], total: 0 }
}
export async function getUnreadCount() {
  return { unread_count: 0 }
}
export async function markFollowsViewed() {
  return { ok: true }
}
export async function removeFollow() {
  return null
}
export async function submitBannerApplication() {
  return null
}
