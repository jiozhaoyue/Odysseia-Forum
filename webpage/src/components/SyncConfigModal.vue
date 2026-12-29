<template>
  <Teleport to="body">
    <Transition name="modal">
      <div
        v-if="store.syncModalVisible"
        class="fixed inset-0 z-[100] bg-black/85 backdrop-blur-md flex items-center justify-center p-4"
        @click="store.syncModalVisible = false"
      >
        <Transition name="modal-card" appear>
          <div class="banner-application-content is-wide" @click.stop>
            <div class="banner-application-header">
              <h3 class="text-lg font-bold text-white flex items-center gap-2">
                <AppIcon name="tune" size-class="w-5 h-5 text-discord-primary" />
                同步与系统参数
              </h3>
              <button class="close-btn" aria-label="关闭" @click="store.syncModalVisible = false">
                <AppIcon name="close" size-class="w-5 h-5" />
              </button>
            </div>

            <!-- Upstream rules-notice style plain status line (no rainbow pill salad) -->
            <div class="banner-rules-notice flex-wrap justify-between gap-2">
              <div class="flex items-center gap-2 min-w-0 flex-wrap">
                <AppIcon name="info" size-class="w-4 h-4 flex-shrink-0" />
                <span>{{ statusLine }}</span>
              </div>
              <button
                type="button"
                class="rules-link"
                :disabled="triggering"
                @click="runNow"
              >
                {{ triggering ? '同步中...' : '立即同步一次' }}
              </button>
            </div>

            <form class="banner-application-form custom-scrollbar" @submit.prevent="save">
              <div v-if="meta.last_run_at || meta.next_run_text || lastResultText" class="form-hint mb-3 leading-relaxed">
                <div>上次同步：{{ meta.last_run_at || '暂无记录' }} · 下次窗口：{{ meta.next_run_text || '待触发' }}</div>
                <div v-if="lastResultText">{{ lastResultText }}</div>
              </div>

              <div class="form-section-title" style="margin-top: 0">抓取策略</div>

              <div class="grid grid-cols-1 sm:grid-cols-2 gap-2.5 mb-4">
                <label class="form-check"><input v-model="form.enabled" type="checkbox"> 启用定时自动同步</label>
                <label class="form-check"><input v-model="form.include_active_threads" type="checkbox"> 同步活跃帖子</label>
                <label class="form-check"><input v-model="form.backfill_archived" type="checkbox"> 轮转回溯归档帖</label>
                <label class="form-check"><input v-model="form.settings.fetch_starter_message" type="checkbox"> 缺省时额外抓取首楼</label>
                <label class="form-check"><input v-model="form.sync_images" type="checkbox"> 记录原图链接</label>
              </div>

              <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div class="form-group">
                  <label>鉴权模式前缀</label>
                  <select v-model="authModeChoice" @change="onAuthChoiceChange">
                    <option value="">直传令牌（无前缀）</option>
                    <option value="Bot">Bot 前缀</option>
                    <option value="custom">自定义前缀</option>
                  </select>
                </div>
                <div v-if="authModeChoice === 'custom'" class="form-group">
                  <label>自定义前缀</label>
                  <input v-model="form.auth_prefix" type="text" placeholder="例如 Bearer">
                </div>
              </div>

              <div class="grid grid-cols-2 sm:grid-cols-4 gap-3">
                <div class="form-group">
                  <label>最小间隔（分）</label>
                  <input v-model.number="form.min_interval_minutes" type="number" min="1" max="10080">
                </div>
                <div class="form-group">
                  <label>最大间隔（分）</label>
                  <input v-model.number="form.max_interval_minutes" type="number" min="1" max="10080">
                </div>
                <div class="form-group">
                  <label>每轮频道数</label>
                  <input v-model.number="form.channels_per_run" type="number" min="1" max="50">
                </div>
                <div class="form-group">
                  <label>每频道条数</label>
                  <input v-model.number="form.threads_per_channel" type="number" min="1" max="100">
                </div>
              </div>

              <div class="grid grid-cols-2 sm:grid-cols-3 gap-3">
                <div class="form-group">
                  <label>复核冷却（时）</label>
                  <input v-model.number="form.settings.reconcile_cooldown_hours" type="number" min="0" max="720">
                </div>
                <div class="form-group">
                  <label>429 冷却（分）</label>
                  <input v-model.number="form.settings.max_429_cooldown_minutes" type="number" min="1" max="1440">
                </div>
                <div class="form-group col-span-2 sm:col-span-1">
                  <label>请求超时（ms）</label>
                  <input v-model.number="form.settings.request_timeout_ms" type="number" min="1000" max="30000">
                </div>
              </div>

              <div class="form-group">
                <label>服务器白名单</label>
                <textarea v-model="guildIdsText" rows="2" class="font-mono text-xs" placeholder="逗号或换行分隔，留空自动识别" />
              </div>

              <div class="form-group">
                <div class="flex items-center justify-between gap-2 mb-1">
                  <label class="!mb-0">频道白名单（已选 {{ parsedChannelCount }} 个）</label>
                  <button
                    type="button"
                    class="text-xs text-discord-primary hover:underline disabled:opacity-50"
                    :disabled="syncingTree"
                    @click="refreshChannelTree"
                  >
                    {{ syncingTree ? '同步真频道树中...' : '刷新真频道树' }}
                  </button>
                </div>
                <div v-if="allChannels.length" class="max-h-44 overflow-y-auto custom-scrollbar rounded-lg border border-white/10 bg-discord-sidebar/60 p-2 space-y-2 mb-2">
                  <div v-for="grp in groupedAdminChannels" :key="grp.key" class="space-y-1">
                    <div class="text-[11px] font-bold text-discord-muted px-1">{{ grp.label }}</div>
                    <div class="grid grid-cols-1 sm:grid-cols-2 gap-1">
                      <label
                        v-for="ch in grp.items"
                        :key="ch.channel_id"
                        class="flex items-center gap-1.5 text-xs text-gray-200 px-1.5 py-1 rounded hover:bg-white/5 cursor-pointer"
                      >
                        <input
                          type="checkbox"
                          :checked="selectedChannelSet.has(String(ch.channel_id))"
                          @change="toggleChannelId(String(ch.channel_id))"
                        >
                        <span class="truncate flex-1"># {{ ch.name || ch.channel_id }}</span>
                        <span class="text-[10px] text-discord-muted">{{ ch.thread_count || 0 }}</span>
                      </label>
                    </div>
                  </div>
                </div>
                <textarea v-model="channelIdsText" rows="2" class="font-mono text-xs" placeholder="论坛频道 ID，逗号或换行分隔（支持手动补充）" />
              </div>

              <div v-if="recordTypes.length || crawlEvents.length" class="form-group">
                <label>保护与事件记录摘要（类型白名单 {{ recordTypes.length }} 项 · 最近 {{ crawlEvents.length }} 条）</label>
                <div class="max-h-36 overflow-y-auto custom-scrollbar rounded-lg border border-white/10 bg-discord-sidebar/60 p-2 text-[11px] space-y-1 font-mono">
                  <div v-for="ev in crawlEvents.slice(0, 12)" :key="ev.event_id" class="flex items-center justify-between gap-2 text-gray-300">
                    <span class="truncate"><span class="text-discord-primary">{{ ev.type_code }}</span> {{ ev.target_id || ev.channel_id || '' }}</span>
                    <span class="text-discord-muted flex-shrink-0">{{ (ev.ts_iso || '').slice(5, 19).replace('T', ' ') }}</span>
                  </div>
                  <div v-if="!crawlEvents.length" class="text-discord-muted">暂无近期抓取/保护事件</div>
                </div>
              </div>

              <div class="form-group">
                <label>API 基址</label>
                <input v-model="form.settings.api_base" type="text" class="font-mono" placeholder="https://discord.com/api/v10">
                <span class="form-hint">可切换为自建出口代理地址，免重新部署</span>
              </div>

              <div class="form-section-title">站点与排序参数</div>

              <div class="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <div class="form-group">
                  <label>站点标题</label>
                  <input v-model="form.settings.site_title" type="text">
                </div>
                <div class="form-group">
                  <label>默认排序</label>
                  <select v-model="form.settings.default_sort_method">
                    <option value="comprehensive">综合排序</option>
                    <option value="last_active">最近活跃</option>
                    <option value="created_at">最新发布</option>
                    <option value="reaction_count">点赞最多</option>
                    <option value="reply_count">回复最多</option>
                    <option value="updated_at">最近更新</option>
                  </select>
                </div>
                <div class="form-group">
                  <label>每页数量</label>
                  <input v-model.number="form.settings.default_page_size" type="number" min="1" max="100">
                </div>
              </div>

              <div class="grid grid-cols-2 sm:grid-cols-4 gap-3">
                <div class="form-group">
                  <label>强度权重</label>
                  <input v-model.number="form.settings.ucb_strength_weight" type="number" step="0.1" min="0" max="100">
                </div>
                <div class="form-group">
                  <label>探索系数</label>
                  <input v-model.number="form.settings.ucb_exploration_factor" type="number" step="0.1" min="0" max="100">
                </div>
                <div class="form-group">
                  <label>候选池</label>
                  <input v-model.number="form.settings.ucb_pool_size" type="number" min="50" max="2000">
                </div>
                <div class="form-group">
                  <label>标签上限</label>
                  <input v-model.number="form.settings.available_tags_limit" type="number" min="10" max="500">
                </div>
              </div>

              <div class="grid grid-cols-2 gap-3">
                <div class="form-group">
                  <label>图片刷新冷却（秒）</label>
                  <input v-model.number="form.settings.refresh_cooldown_s" type="number" min="10" max="3600">
                </div>
                <div class="form-group">
                  <label>单批刷新上限</label>
                  <input v-model.number="form.settings.refresh_batch_limit" type="number" min="1" max="50">
                </div>
              </div>

              <div class="form-section-title flex items-center justify-between">
                <span>实时检测与报警</span>
                <button
                  type="button"
                  class="rules-link normal-case tracking-normal text-xs"
                  :disabled="testingAlert"
                  @click="sendTestAlert"
                >
                  {{ testingAlert ? '发送中...' : '发送测试告警' }}
                </button>
              </div>

              <div class="grid grid-cols-1 sm:grid-cols-2 gap-2.5 mb-4">
                <label class="form-check"><input v-model="form.settings.alert_enabled" type="checkbox"> 启用异常/恢复 Webhook 报警</label>
                <label class="form-check"><input v-model="form.settings.alert_on_429" type="checkbox"> 触发 429 限流时提醒</label>
              </div>

              <div class="grid grid-cols-2 gap-3">
                <div class="form-group">
                  <label>告警冷却（分）</label>
                  <input v-model.number="form.settings.alert_cooldown_minutes" type="number" min="1" max="1440">
                </div>
                <div class="form-group">
                  <label>超时告警阈值（时）</label>
                  <input v-model.number="form.settings.stale_alert_hours" type="number" min="1" max="168">
                </div>
              </div>
              <span class="form-hint mb-2">告警与心跳地址仅经 Secret（ALERT_WEBHOOK_URL / HEARTBEAT_URL）注入，页面不回显。</span>

              <div class="form-section-title flex items-center justify-between">
                <span>Banner 审核队列（{{ bannerItems.length }}）</span>
                <button type="button" class="rules-link normal-case tracking-normal text-xs" @click="loadAdminExtras">刷新</button>
              </div>

              <div v-if="!bannerItems.length" class="form-hint mb-2">暂无 Banner 申请记录。</div>
              <div v-else class="divide-y divide-white/5 mb-2">
                <div
                  v-for="b in bannerItems.slice(0, 10)"
                  :key="b.banner_id"
                  class="py-2.5 flex items-center justify-between gap-3 text-xs"
                >
                  <div class="min-w-0">
                    <div class="text-gray-200 truncate">{{ b.title || b.thread_id }}</div>
                    <div class="text-[#72767d] truncate">{{ b.status }} · 申请人 {{ b.applicant_id || '-' }}</div>
                  </div>
                  <div class="flex items-center gap-3 flex-shrink-0">
                    <button v-if="b.status !== 'approved'" type="button" class="text-[#57f287] hover:underline" @click="reviewBanner(b.banner_id, 'approved')">通过</button>
                    <button v-if="b.status === 'pending'" type="button" class="text-discord-muted hover:text-white" @click="reviewBanner(b.banner_id, 'rejected')">驳回</button>
                    <button type="button" class="text-discord-red hover:underline" @click="removeBanner(b.banner_id)">删除</button>
                  </div>
                </div>
              </div>

              <Transition name="fade">
                <div v-if="statusMsg" :class="statusError ? 'form-error' : 'form-ok'">{{ statusMsg }}</div>
              </Transition>

              <div class="form-actions">
                <button type="button" class="btn-cancel" @click="resetTimer">重置倒计时</button>
                <button type="submit" class="btn-submit" :disabled="saving">
                  {{ saving ? '保存中...' : '保存配置' }}
                </button>
              </div>
            </form>
          </div>
        </Transition>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup>
import { ref, reactive, computed, watch } from 'vue'
import AppIcon from './AppIcon.vue'
import { useAppStore } from '../stores/app'
import {
  getSyncConfig,
  saveSyncConfig,
  triggerSync,
  getChannels,
  syncGuildChannels,
  getRecordTypes,
  getCrawlEvents,
  getAdminStatus,
  testAlertWebhook,
  getAdminBanners,
  moderateBanner,
  deleteAdminBanner,
} from '../api'

const store = useAppStore()
const saving = ref(false)
const triggering = ref(false)
const testingAlert = ref(false)
const adminStatus = ref(null)
const bannerItems = ref([])
const statusMsg = ref('')
const statusError = ref(false)
const authModeChoice = ref('')
const guildIdsText = ref('')
const channelIdsText = ref('')

const meta = reactive({
  token_configured: false,
  alert_webhook_configured: false,
  heartbeat_configured: false,
  last_run_at: null,
  next_run_text: '',
  last_result: {},
  progress: null,
})

const form = reactive({
  enabled: true,
  auth_prefix: '',
  min_interval_minutes: 180,
  max_interval_minutes: 420,
  channels_per_run: 2,
  threads_per_channel: 25,
  include_active_threads: true,
  backfill_archived: true,
  sync_images: false,
  settings: {
    api_base: 'https://discord.com/api/v10',
    site_title: '',
    reconcile_cooldown_hours: 12,
    fetch_starter_message: false,
    max_429_cooldown_minutes: 60,
    request_timeout_ms: 15000,
    default_sort_method: 'comprehensive',
    default_page_size: 24,
    ucb_strength_weight: 1.0,
    ucb_exploration_factor: 1.0,
    ucb_pool_size: 500,
    available_tags_limit: 100,
    refresh_cooldown_s: 180,
    refresh_batch_limit: 20,
    alert_enabled: true,
    alert_cooldown_minutes: 60,
    stale_alert_hours: 14,
    alert_on_429: false,
  },
})

function splitIds(text) {
  return String(text || '').split(/[\s,，]+/).map((s) => s.trim()).filter(Boolean)
}

const allChannels = ref([])
const recordTypes = ref([])
const crawlEvents = ref([])
const syncingTree = ref(false)
const parsedChannelCount = computed(() => splitIds(channelIdsText.value).length)
const selectedChannelSet = computed(() => new Set(splitIds(channelIdsText.value)))

const groupedAdminChannels = computed(() => {
  const map = new Map()
  for (const ch of allChannels.value) {
    const key = `${ch.guild_id || ''}::${ch.category_name || '未分类'}`
    if (!map.has(key)) {
      const gLabel = ch.guild_name || ch.guild_id || '服务器'
      map.set(key, { key, label: `${gLabel} / ${ch.category_name || '频道'}`, items: [] })
    }
    map.get(key).items.push(ch)
  }
  return Array.from(map.values())
})

function toggleChannelId(cid) {
  const cur = new Set(splitIds(channelIdsText.value))
  if (cur.has(cid)) cur.delete(cid)
  else cur.add(cid)
  channelIdsText.value = Array.from(cur).join('\n')
}

async function loadChannelTreeAndEvents() {
  const [chs, rts, evs] = await Promise.all([
    getChannels('', true),
    getRecordTypes(),
    getCrawlEvents(30),
  ])
  if (Array.isArray(chs)) allChannels.value = chs
  if (rts && Array.isArray(rts.items)) recordTypes.value = rts.items
  if (evs && Array.isArray(evs.items)) crawlEvents.value = evs.items
}

async function refreshChannelTree() {
  syncingTree.value = true
  try {
    await syncGuildChannels()
    await loadChannelTreeAndEvents()
    await store.loadChannels()
  } finally {
    syncingTree.value = false
  }
}

const statusLine = computed(() => {
  const parts = [
    meta.token_configured ? '令牌已配' : '待配令牌',
    form.enabled ? '自动同步开' : '自动同步停',
  ]
  if (adminStatus.value) {
    parts.push(
      adminStatus.value.healthy
        ? '状态健康'
        : (adminStatus.value.stale ? '超时未同步' : `异常 ${adminStatus.value.consecutive_failures} 次`),
    )
  }
  parts.push(meta.alert_webhook_configured ? 'Webhook 已配' : 'Webhook 未配')
  parts.push(meta.heartbeat_configured ? '心跳已配' : '心跳未配')
  if (meta.progress) {
    parts.push(`频道 ${meta.progress.discovered_channels}/${meta.progress.total_channels}`)
  }
  return parts.join(' · ')
})

const lastResultText = computed(() => {
  const r = meta.last_result || {}
  if (!Object.keys(r).length) return ''
  if (r.skipped) return `上次状态：已跳过（${r.reason || ''}）`
  const errs = Array.isArray(r.errors) ? r.errors : []
  const errSummary = errs.length
    ? ` · 异常 ${errs.length}（${errs.slice(0, 2).map((e) => `${e.scope}:${e.status || e.error || 'err'}`).join(', ')}）`
    : ''
  return `上次结果：活跃 ${r.active_synced ?? 0} 条 · 归档 ${r.archived_synced ?? 0} 条 · 轮转 ${(r.channels_checked || []).length} 频道${r.rate_limited ? ' · 触发限流退避' : ''}${errSummary}`
})

function applyConfig(cfg) {
  if (!cfg) return
  form.enabled = Boolean(cfg.enabled)
  form.auth_prefix = String(cfg.auth_prefix || '')
  authModeChoice.value = form.auth_prefix === '' ? '' : (form.auth_prefix === 'Bot' ? 'Bot' : 'custom')
  form.min_interval_minutes = Number(cfg.min_interval_minutes ?? 180)
  form.max_interval_minutes = Number(cfg.max_interval_minutes ?? 420)
  form.channels_per_run = Number(cfg.channels_per_run ?? 2)
  form.threads_per_channel = Number(cfg.threads_per_channel ?? 25)
  form.include_active_threads = Boolean(cfg.include_active_threads)
  form.backfill_archived = Boolean(cfg.backfill_archived)
  form.sync_images = Boolean(cfg.sync_images)
  guildIdsText.value = (cfg.guild_ids || []).join('\n')
  channelIdsText.value = (cfg.channel_ids || []).join('\n')
  if (cfg.settings && typeof cfg.settings === 'object') {
    Object.assign(form.settings, cfg.settings)
  }
  meta.token_configured = Boolean(cfg.token_configured)
  meta.alert_webhook_configured = Boolean(cfg.alert_webhook_configured)
  meta.heartbeat_configured = Boolean(cfg.heartbeat_configured)
  meta.last_run_at = cfg.last_run_at || null
  meta.last_result = cfg.last_result || {}
  meta.progress = cfg.progress || null
  meta.next_run_text = cfg.next_run_after_ms
    ? new Date(Number(cfg.next_run_after_ms)).toLocaleString()
    : '就绪（下次唤醒即执行）'
}

function onAuthChoiceChange() {
  if (authModeChoice.value === '') form.auth_prefix = ''
  else if (authModeChoice.value === 'Bot') form.auth_prefix = 'Bot'
}

async function loadAdminExtras() {
  const [st, bn] = await Promise.all([getAdminStatus(), getAdminBanners()])
  if (st) adminStatus.value = st
  if (bn && Array.isArray(bn.items)) bannerItems.value = bn.items
}

watch(() => store.syncModalVisible, async (visible) => {
  if (!visible) return
  statusMsg.value = ''
  const [cfg] = await Promise.all([getSyncConfig(), loadChannelTreeAndEvents(), loadAdminExtras()])
  if (cfg) {
    applyConfig(cfg)
  } else {
    statusError.value = true
    statusMsg.value = '无管理员权限或加载同步配置失败'
  }
})

async function persist(extra = {}) {
  saving.value = true
  statusMsg.value = ''
  const payload = {
    enabled: form.enabled,
    auth_prefix: form.auth_prefix,
    guild_ids: splitIds(guildIdsText.value),
    channel_ids: splitIds(channelIdsText.value),
    min_interval_minutes: form.min_interval_minutes,
    max_interval_minutes: Math.max(form.min_interval_minutes, form.max_interval_minutes),
    channels_per_run: form.channels_per_run,
    threads_per_channel: form.threads_per_channel,
    include_active_threads: form.include_active_threads,
    backfill_archived: form.backfill_archived,
    sync_images: form.sync_images,
    settings: { ...form.settings },
    ...extra,
  }
  const saved = await saveSyncConfig(payload)
  saving.value = false
  if (saved) {
    applyConfig(saved)
    await store.loadRuntimeConfig()
    statusError.value = false
    statusMsg.value = extra.reset_timer ? '配置已保存，下次唤醒将立即执行' : '配置已热更新生效'
    store.showToast('系统参数已保存')
  } else {
    statusError.value = true
    statusMsg.value = '保存失败，请确认当前服务支持运行期配置写入'
  }
}

async function save() { await persist() }
async function resetTimer() { await persist({ reset_timer: true }) }

async function runNow() {
  triggering.value = true
  statusMsg.value = ''
  const res = await triggerSync(true)
  triggering.value = false
  if (!res) {
    statusError.value = true
    statusMsg.value = '当前节点不支持手动触发同步（或无管理员权限）'
    return
  }
  if (res.skipped) {
    statusError.value = true
    statusMsg.value = `已跳过：${res.reason || '未满足执行条件'}`
  } else {
    statusError.value = false
    statusMsg.value = `同步完成：活跃 ${res.active_synced ?? 0} 条，归档 ${res.archived_synced ?? 0} 条`
    await store.loadChannels()
  }
  const cfg = await getSyncConfig()
  if (cfg) applyConfig(cfg)
  await loadAdminExtras()
}

async function sendTestAlert() {
  testingAlert.value = true
  statusMsg.value = ''
  const res = await testAlertWebhook()
  testingAlert.value = false
  if (res?.sent) {
    statusError.value = false
    statusMsg.value = '测试告警已发送'
  } else {
    statusError.value = true
    statusMsg.value = `测试告警未发送（${res?.reason || res?.error || '请确认已配置 ALERT_WEBHOOK_URL Secret'}）`
  }
}

async function reviewBanner(bannerId, status) {
  const res = await moderateBanner(bannerId, status)
  if (res) {
    store.showToast(status === 'approved' ? '已通过 Banner' : '已驳回 Banner')
    await Promise.all([loadAdminExtras(), store.loadBanners()])
  }
}

async function removeBanner(bannerId) {
  const res = await deleteAdminBanner(bannerId)
  if (res?.ok) {
    store.showToast('已删除 Banner')
    await Promise.all([loadAdminExtras(), store.loadBanners()])
  }
}
</script>
