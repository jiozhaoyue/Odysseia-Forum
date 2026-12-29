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
import { getSyncConfig, saveSyncConfig, triggerSync } from '../api'

const store = useAppStore()
const saving = ref(false)
const triggering = ref(false)
const statusMsg = ref('')
const statusError = ref(false)
const authModeChoice = ref('')
const guildIdsText = ref('')
const channelIdsText = ref('')

const meta = reactive({
  token_configured: false,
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

watch(() => store.syncModalVisible, async (visible) => {
  if (!visible) return
  statusMsg.value = ''
  const cfg = await getSyncConfig()
  if (cfg) {
    applyConfig(cfg)
  } else {
    statusError.value = true
    statusMsg.value = '加载同步配置失败，请检查会话状态'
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
