<template>
  <Teleport to="body">
    <div
      v-if="store.syncModalVisible"
      class="fixed inset-0 z-50 bg-black/70 backdrop-blur-sm flex items-center justify-center p-4"
      @click.self="store.syncModalVisible = false"
    >
      <div class="bg-discord-sidebar rounded-2xl border border-white/10 w-full max-w-2xl overflow-hidden shadow-2xl">
        <div class="flex items-center justify-between px-5 py-4 border-b border-white/10">
          <div class="flex items-center gap-2 min-w-0">
            <AppIcon name="tune" size-class="w-4 h-4 text-discord-primary" />
            <h3 class="text-white font-bold text-base truncate">同步与系统参数</h3>
          </div>
          <button
            class="text-discord-muted hover:text-white p-1"
            aria-label="关闭"
            @click="store.syncModalVisible = false"
          >
            <AppIcon name="close" />
          </button>
        </div>

        <form class="p-5 space-y-5 max-h-[72vh] overflow-y-auto custom-scrollbar text-xs" @submit.prevent="save">
          <!-- Status summary -->
          <section class="p-3.5 rounded-xl bg-discord-element/70 border border-white/10 space-y-2">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex flex-wrap items-center gap-2">
                <span
                  class="px-2 py-0.5 rounded-full text-[11px] font-medium"
                  :class="meta.token_configured ? 'bg-emerald-500/20 text-emerald-300' : 'bg-amber-500/20 text-amber-300'"
                >
                  {{ meta.token_configured ? '令牌已配置' : '待配置令牌' }}
                </span>
                <span
                  class="px-2 py-0.5 rounded-full text-[11px] font-medium"
                  :class="form.enabled ? 'bg-discord-primary/20 text-discord-primary' : 'bg-white/10 text-discord-muted'"
                >
                  {{ form.enabled ? '自动同步已开启' : '自动同步已暂停' }}
                </span>
                <span
                  v-if="adminStatus"
                  class="px-2 py-0.5 rounded-full text-[11px] font-medium"
                  :class="adminStatus.healthy ? 'bg-emerald-500/20 text-emerald-300' : 'bg-red-500/20 text-red-300'"
                >
                  {{ adminStatus.healthy ? '健康' : (adminStatus.stale ? '超时未同步' : `异常(${adminStatus.consecutive_failures})`) }}
                </span>
                <span
                  class="px-2 py-0.5 rounded-full text-[11px] font-medium"
                  :class="meta.alert_webhook_configured ? 'bg-sky-500/20 text-sky-300' : 'bg-white/10 text-discord-muted'"
                >
                  {{ meta.alert_webhook_configured ? 'Webhook 已配' : 'Webhook 未配' }}
                </span>
                <span
                  class="px-2 py-0.5 rounded-full text-[11px] font-medium"
                  :class="meta.heartbeat_configured ? 'bg-sky-500/20 text-sky-300' : 'bg-white/10 text-discord-muted'"
                >
                  {{ meta.heartbeat_configured ? '心跳已配' : '心跳未配' }}
                </span>
              </div>
              <button
                type="button"
                :disabled="triggering"
                class="px-3 py-1.5 rounded-lg bg-discord-primary hover:bg-discord-hover text-white font-medium disabled:opacity-50"
                @click="runNow"
              >
                {{ triggering ? '同步中...' : '立即同步一次' }}
              </button>
            </div>
            <div class="grid grid-cols-1 sm:grid-cols-2 gap-1.5 text-[11px] text-discord-muted">
              <div class="truncate">上次同步：{{ meta.last_run_at || '暂无记录' }}</div>
              <div class="truncate">下次窗口：{{ meta.next_run_text || '待触发' }}</div>
            </div>
            <div v-if="meta.progress" class="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px] text-gray-300 pt-1">
              <div class="px-2 py-1 rounded bg-black/20">白名单 {{ meta.progress.total_channels }} 频道</div>
              <div class="px-2 py-1 rounded bg-black/20">已巡检 {{ meta.progress.discovered_channels }}</div>
              <div class="px-2 py-1 rounded bg-black/20">回溯中 {{ meta.progress.backfilling_channels }}</div>
              <div class="px-2 py-1 rounded bg-black/20">已完成 {{ meta.progress.reconciled_channels }}</div>
            </div>
            <div v-if="lastResultText" class="text-[11px] text-gray-300 break-words">
              {{ lastResultText }}
            </div>
          </section>

          <!-- Sync cadence & scope -->
          <section class="space-y-3">
            <h4 class="font-semibold text-white text-sm">抓取策略</h4>
            <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <label class="flex items-center gap-2 text-gray-200 cursor-pointer">
                <input v-model="form.enabled" type="checkbox"> 启用定时自动同步
              </label>
              <label class="flex items-center gap-2 text-gray-200 cursor-pointer">
                <input v-model="form.include_active_threads" type="checkbox"> 同步全服活跃帖
              </label>
              <label class="flex items-center gap-2 text-gray-200 cursor-pointer">
                <input v-model="form.backfill_archived" type="checkbox"> 轮转回溯归档帖
              </label>
              <label class="flex items-center gap-2 text-gray-200 cursor-pointer">
                <input v-model="form.settings.fetch_starter_message" type="checkbox"> 额外抓取首楼摘要与赞数
              </label>
              <label class="flex items-center gap-2 text-gray-200 cursor-pointer">
                <input v-model="form.sync_images" type="checkbox"> 记录原图链接
              </label>
            </div>

            <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label class="block text-discord-muted mb-1">鉴权模式前缀</label>
                <select v-model="authModeChoice" class="filter-input" @change="onAuthChoiceChange">
                  <option value="">直传令牌（无前缀）</option>
                  <option value="Bot">Bot 前缀</option>
                  <option value="custom">自定义前缀</option>
                </select>
              </div>
              <div v-if="authModeChoice === 'custom'">
                <label class="block text-discord-muted mb-1">自定义前缀</label>
                <input v-model="form.auth_prefix" class="filter-input" placeholder="例如 Bearer">
              </div>
            </div>

            <div class="grid grid-cols-2 sm:grid-cols-4 gap-3">
              <div>
                <label class="block text-discord-muted mb-1">最小间隔（分）</label>
                <input v-model.number="form.min_interval_minutes" type="number" min="1" max="10080" class="filter-input">
              </div>
              <div>
                <label class="block text-discord-muted mb-1">最大间隔（分）</label>
                <input v-model.number="form.max_interval_minutes" type="number" min="1" max="10080" class="filter-input">
              </div>
              <div>
                <label class="block text-discord-muted mb-1">每轮频道数</label>
                <input v-model.number="form.channels_per_run" type="number" min="1" max="50" class="filter-input">
              </div>
              <div>
                <label class="block text-discord-muted mb-1">每频道条数</label>
                <input v-model.number="form.threads_per_channel" type="number" min="1" max="100" class="filter-input">
              </div>
            </div>

            <div class="grid grid-cols-2 sm:grid-cols-3 gap-3">
              <div>
                <label class="block text-discord-muted mb-1">已扫完复核冷却（时）</label>
                <input v-model.number="form.settings.reconcile_cooldown_hours" type="number" min="0" max="720" class="filter-input">
              </div>
              <div>
                <label class="block text-discord-muted mb-1">429 最大冷却（分）</label>
                <input v-model.number="form.settings.max_429_cooldown_minutes" type="number" min="1" max="1440" class="filter-input">
              </div>
              <div class="col-span-2 sm:col-span-1">
                <label class="block text-discord-muted mb-1">请求超时（毫秒）</label>
                <input v-model.number="form.settings.request_timeout_ms" type="number" min="1000" max="30000" class="filter-input">
              </div>
            </div>

            <div>
              <label class="block text-discord-muted mb-1">服务器白名单（逗号或换行分隔，留空自动从已索引频道识别）</label>
              <textarea v-model="guildIdsText" rows="2" class="filter-input font-mono" placeholder="服务器 ID" />
            </div>

            <div>
              <label class="block text-discord-muted mb-1">频道白名单（{{ parsedChannelCount }} 个，留空则轮转全部已索引频道）</label>
              <textarea v-model="channelIdsText" rows="3" class="filter-input font-mono" placeholder="论坛频道 ID，逗号或换行分隔" />
            </div>

            <div>
              <label class="block text-discord-muted mb-1">API 基址（可切换自建出口代理）</label>
              <input v-model="form.settings.api_base" class="filter-input font-mono" placeholder="https://discord.com/api/v10">
            </div>
          </section>

          <hr class="border-white/10">

          <!-- Runtime site & ranking knobs -->
          <section class="space-y-3">
            <h4 class="font-semibold text-white text-sm">站点与排序参数</h4>
            <div class="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <div>
                <label class="block text-discord-muted mb-1">站点标题</label>
                <input v-model="form.settings.site_title" class="filter-input">
              </div>
              <div>
                <label class="block text-discord-muted mb-1">默认排序</label>
                <select v-model="form.settings.default_sort_method" class="filter-input">
                  <option value="comprehensive">综合排序</option>
                  <option value="last_active">最近活跃</option>
                  <option value="created_at">最新发布</option>
                  <option value="reaction_count">点赞最多</option>
                  <option value="reply_count">回复最多</option>
                  <option value="updated_at">最近更新</option>
                </select>
              </div>
              <div>
                <label class="block text-discord-muted mb-1">默认每页数量</label>
                <input v-model.number="form.settings.default_page_size" type="number" min="1" max="100" class="filter-input">
              </div>
            </div>

            <div class="grid grid-cols-2 sm:grid-cols-4 gap-3">
              <div>
                <label class="block text-discord-muted mb-1">UCB1 强度权重</label>
                <input v-model.number="form.settings.ucb_strength_weight" type="number" step="0.1" min="0" max="100" class="filter-input">
              </div>
              <div>
                <label class="block text-discord-muted mb-1">UCB1 探索系数</label>
                <input v-model.number="form.settings.ucb_exploration_factor" type="number" step="0.1" min="0" max="100" class="filter-input">
              </div>
              <div>
                <label class="block text-discord-muted mb-1">综合排序候选池</label>
                <input v-model.number="form.settings.ucb_pool_size" type="number" min="50" max="2000" class="filter-input">
              </div>
              <div>
                <label class="block text-discord-muted mb-1">标签云上限</label>
                <input v-model.number="form.settings.available_tags_limit" type="number" min="10" max="500" class="filter-input">
              </div>
            </div>

            <div class="grid grid-cols-2 gap-3">
              <div>
                <label class="block text-discord-muted mb-1">图片刷新冷却（秒）</label>
                <input v-model.number="form.settings.refresh_cooldown_s" type="number" min="10" max="3600" class="filter-input">
              </div>
              <div>
                <label class="block text-discord-muted mb-1">图片单批刷新上限</label>
                <input v-model.number="form.settings.refresh_batch_limit" type="number" min="1" max="50" class="filter-input">
              </div>
            </div>
          </section>

          <hr class="border-white/10">

          <!-- Monitoring & Alerting -->
          <section class="space-y-3">
            <div class="flex items-center justify-between gap-2">
              <h4 class="font-semibold text-white text-sm">实时检测与报警</h4>
              <button
                type="button"
                :disabled="testingAlert"
                class="px-3 py-1 rounded-lg bg-discord-element hover:bg-discord-primary/30 border border-white/10 text-gray-200 disabled:opacity-50"
                @click="sendTestAlert"
              >
                {{ testingAlert ? '发送中...' : '发送测试告警' }}
              </button>
            </div>
            <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <label class="flex items-center gap-2 text-gray-200 cursor-pointer">
                <input v-model="form.settings.alert_enabled" type="checkbox"> 启用异常/恢复 Webhook 报警
              </label>
              <label class="flex items-center gap-2 text-gray-200 cursor-pointer">
                <input v-model="form.settings.alert_on_429" type="checkbox"> 触发 429 限流时也发送提醒
              </label>
            </div>
            <div class="grid grid-cols-2 gap-3">
              <div>
                <label class="block text-discord-muted mb-1">告警冷却（分钟）</label>
                <input v-model.number="form.settings.alert_cooldown_minutes" type="number" min="1" max="1440" class="filter-input">
              </div>
              <div>
                <label class="block text-discord-muted mb-1">超时未成功告警阈值（小时）</label>
                <input v-model.number="form.settings.stale_alert_hours" type="number" min="1" max="168" class="filter-input">
              </div>
            </div>
            <p class="text-[11px] text-discord-muted">
              告警地址与死信心跳 URL 仅通过 Secret（ALERT_WEBHOOK_URL / HEARTBEAT_URL）注入，不在页面回显。
            </p>
          </section>

          <hr class="border-white/10">

          <!-- Banner Moderation -->
          <section class="space-y-2.5">
            <div class="flex items-center justify-between gap-2">
              <h4 class="font-semibold text-white text-sm">Banner 审核队列（{{ bannerItems.length }}）</h4>
              <button
                type="button"
                class="px-2.5 py-1 rounded bg-discord-element text-discord-muted hover:text-white"
                @click="loadAdminExtras"
              >
                刷新
              </button>
            </div>
            <div v-if="!bannerItems.length" class="text-[11px] text-discord-muted">暂无 Banner 申请记录。</div>
            <div v-else class="space-y-2">
              <div
                v-for="b in bannerItems.slice(0, 10)"
                :key="b.banner_id"
                class="flex items-center justify-between gap-2 p-2.5 rounded-lg bg-discord-element/60 border border-white/10"
              >
                <div class="min-w-0">
                  <div class="text-gray-200 truncate">{{ b.title || b.thread_id }}</div>
                  <div class="text-[10px] text-discord-muted truncate">{{ b.status }} · 申请人 {{ b.applicant_id || '-' }}</div>
                </div>
                <div class="flex items-center gap-1.5 flex-shrink-0">
                  <button
                    v-if="b.status !== 'approved'"
                    type="button"
                    class="px-2 py-1 rounded bg-emerald-600/80 hover:bg-emerald-500 text-white text-[11px]"
                    @click="reviewBanner(b.banner_id, 'approved')"
                  >
                    通过
                  </button>
                  <button
                    v-if="b.status === 'pending'"
                    type="button"
                    class="px-2 py-1 rounded bg-amber-600/80 hover:bg-amber-500 text-white text-[11px]"
                    @click="reviewBanner(b.banner_id, 'rejected')"
                  >
                    驳回
                  </button>
                  <button
                    type="button"
                    class="px-2 py-1 rounded bg-red-600/70 hover:bg-red-500 text-white text-[11px]"
                    @click="removeBanner(b.banner_id)"
                  >
                    删除
                  </button>
                </div>
              </div>
            </div>
          </section>

          <p v-if="statusMsg" :class="statusError ? 'text-discord-red' : 'text-emerald-400'">{{ statusMsg }}</p>

          <div class="flex flex-wrap justify-end gap-2 pt-2 border-t border-white/10">
            <button
              type="button"
              class="px-4 py-2 rounded-lg bg-discord-element text-discord-muted hover:text-white"
              @click="resetTimer"
            >
              重置倒计时
            </button>
            <button
              type="submit"
              :disabled="saving"
              class="px-4 py-2 rounded-lg bg-discord-primary hover:bg-discord-hover text-white font-medium disabled:opacity-50"
            >
              {{ saving ? '保存中...' : '保存配置' }}
            </button>
          </div>
        </form>
      </div>
    </div>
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
    site_title: 'Odysseia 索引站',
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

const parsedChannelCount = computed(() => splitIds(channelIdsText.value).length)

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
  const [cfg] = await Promise.all([getSyncConfig(), loadAdminExtras()])
  if (cfg) {
    applyConfig(cfg)
  } else {
    statusError.value = true
    statusMsg.value = '无管理员权限或加载同步配置失败'
  }
})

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

async function save() {
  await persist()
}

async function resetTimer() {
  await persist({ reset_timer: true })
}

async function runNow() {
  triggering.value = true
  statusMsg.value = ''
  const res = await triggerSync(true)
  triggering.value = false
  if (!res) {
    statusError.value = true
    statusMsg.value = '当前节点不支持手动触发同步（或会话已过期）'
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
}
</script>
