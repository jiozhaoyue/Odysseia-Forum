// Rate-limited, cooldown-protected media URL refresh (replaces aggressive 5s polling loop).
import { fetchImages } from '../api'
import { useAppStore } from '../stores/app'
import { normalizeThumbnailList } from '../utils'

const failedImages = new Map()
const attemptedAt = new Map()
let refreshTimer = null
let isRefreshing = false

const FLUSH_INTERVAL_MS = 30000
const COOLDOWN_MS = 180000
const MAX_BATCH = 5

export function scheduleImageRecovery(threadId, channelId) {
  const key = String(threadId)
  const last = attemptedAt.get(key) || 0
  if (last && Date.now() - last < COOLDOWN_MS) return
  if (!failedImages.has(key)) {
    failedImages.set(key, { thread_id: key, channel_id: channelId ? String(channelId) : null })
  }
  ensureTimerRunning()
}

function ensureTimerRunning() {
  if (refreshTimer) return
  refreshTimer = setInterval(flushQueue, FLUSH_INTERVAL_MS)
}

function cleanupTimer() {
  if (failedImages.size === 0 && refreshTimer) {
    clearInterval(refreshTimer)
    refreshTimer = null
  }
}

async function flushQueue() {
  if (failedImages.size === 0 || isRefreshing) {
    cleanupTimer()
    return
  }

  const batch = Array.from(failedImages.entries()).slice(0, MAX_BATCH)
  batch.forEach(([key]) => {
    failedImages.delete(key)
    attemptedAt.set(key, Date.now())
  })

  isRefreshing = true
  const response = await fetchImages(batch.map(([, entry]) => entry))
  isRefreshing = false

  if (!response || !Array.isArray(response.results)) {
    cleanupTimer()
    return
  }

  const store = useAppStore()
  const responseMap = new Map(response.results.map((item) => [String(item.thread_id), item]))
  batch.forEach(([, entry]) => {
    const result = responseMap.get(entry.thread_id)
    if (!result || result.status !== 'cached') return
    const newUrls = normalizeThumbnailList(result.thumbnail_urls)
    if (!newUrls.length) return
    const post = store.results.find((p) => String(p.thread_id) === entry.thread_id)
    if (post) post.thumbnail_urls = newUrls
  })

  cleanupTimer()
}

export function destroyImageRecovery() {
  if (refreshTimer) {
    clearInterval(refreshTimer)
    refreshTimer = null
  }
  failedImages.clear()
  isRefreshing = false
}
