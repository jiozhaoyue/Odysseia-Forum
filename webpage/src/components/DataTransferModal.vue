<template>
  <Teleport to="body">
    <div
      v-if="store.dataModalVisible"
      class="fixed inset-0 z-50 bg-black/70 backdrop-blur-sm flex items-center justify-center p-4"
      @click.self="store.dataModalVisible = false"
    >
      <div class="bg-discord-sidebar rounded-2xl border border-white/10 w-full max-w-lg overflow-hidden shadow-2xl">
        <div class="flex items-center justify-between px-5 py-4 border-b border-white/10">
          <div class="flex items-center gap-2">
            <AppIcon name="sync" size-class="w-4 h-4 text-discord-primary" />
            <h3 class="text-white font-bold text-base">全站数据导入 / 导出</h3>
          </div>
          <button class="text-discord-muted hover:text-white p-1" aria-label="关闭" @click="store.dataModalVisible = false"><AppIcon name="close" /></button>
        </div>

        <div class="p-5 space-y-5 max-h-[70vh] overflow-y-auto custom-scrollbar text-xs">
          <!-- Export -->
          <section class="space-y-2.5">
            <h4 class="font-semibold text-white text-sm">导出 JSON 备份</h4>
            <p class="text-discord-muted">兼容格式：odysseia-backup-v2、原版 Odysseia-Forum v1 表结构与 odysseia-crawler 书单。</p>
            <div class="grid gap-2" :class="auth.isAdmin ? 'grid-cols-1 sm:grid-cols-3' : 'grid-cols-1 sm:grid-cols-2'">
              <button
                class="px-3 py-2.5 rounded-lg bg-discord-element hover:bg-discord-primary/20 border border-white/10 text-gray-100 flex items-center justify-center gap-1.5"
                @click="doExport('personal')"
              >
                <AppIcon name="download" size-class="w-3.5 h-3.5" /> 个人数据
              </button>
              <button
                class="px-3 py-2.5 rounded-lg bg-discord-element hover:bg-discord-primary/20 border border-white/10 text-gray-100 flex items-center justify-center gap-1.5"
                @click="doExport('booklists')"
              >
                <AppIcon name="download" size-class="w-3.5 h-3.5" /> 仅书单
              </button>
              <button
                v-if="auth.isAdmin"
                class="px-3 py-2.5 rounded-lg bg-discord-primary hover:bg-discord-hover text-white flex items-center justify-center gap-1.5 font-medium"
                @click="doExport('all')"
              >
                <AppIcon name="download" size-class="w-3.5 h-3.5" /> 全站数据
              </button>
            </div>
          </section>

          <hr class="border-white/10">

          <!-- Import -->
          <section class="space-y-3">
            <h4 class="font-semibold text-white text-sm">导入 JSON 备份</h4>
            <input
              ref="fileInput"
              type="file"
              accept=".json,application/json"
              class="block w-full text-xs text-discord-muted file:mr-3 file:py-2 file:px-3 file:rounded-lg file:border-0 file:text-xs file:font-medium file:bg-discord-element file:text-white hover:file:bg-discord-primary/40"
              @change="onFileChange"
            >

            <div class="flex flex-wrap gap-4 text-gray-200">
              <label class="flex items-center gap-1.5 cursor-pointer">
                <input v-model="mode" type="radio" value="merge"> 合并 (Merge)
              </label>
              <label class="flex items-center gap-1.5 cursor-pointer">
                <input v-model="mode" type="radio" value="replace"> 覆盖 (Replace)
              </label>
              <label class="flex items-center gap-1.5 cursor-pointer">
                <input v-model="remapOwner" type="checkbox"> 将原版 Discord ID 归入当前账号
              </label>
            </div>

            <div v-if="previewSummary" class="p-3 rounded-lg bg-discord-element/70 border border-white/10 text-gray-200 space-y-1">
              <div class="font-medium text-white">已解析文件：{{ selectedName }}</div>
              <div class="text-discord-muted">{{ previewSummary }}</div>
            </div>

            <p v-if="statusMsg" :class="statusError ? 'text-discord-red' : 'text-discord-green'">{{ statusMsg }}</p>

            <button
              :disabled="!parsedPayload || importing"
              class="w-full py-2.5 rounded-lg bg-discord-primary hover:bg-discord-hover text-white font-medium disabled:opacity-50"
              @click="doImport"
            >
              {{ importing ? '导入中...' : '确认导入' }}
            </button>
          </section>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<script setup>
import { ref } from 'vue'
import AppIcon from './AppIcon.vue'
import { useAppStore } from '../stores/app'
import { useAuthStore } from '../stores/auth'
import { exportSiteData, importSiteData } from '../api'
import { downloadJsonFile } from '../utils'

const store = useAppStore()
const auth = useAuthStore()
const mode = ref('merge')
const remapOwner = ref(true)
const parsedPayload = ref(null)
const selectedName = ref('')
const previewSummary = ref('')
const statusMsg = ref('')
const statusError = ref(false)
const importing = ref(false)

function collectLocalState() {
  const out = { data_saver: localStorage.getItem('data_saver') || '0', banner_collapsed: localStorage.getItem('banner_collapsed') || 'false' }
  return out
}

function restoreLocalState(localState) {
  if (!localState || typeof localState !== 'object') return
  if (localState.data_saver !== undefined) {
    localStorage.setItem('data_saver', String(localState.data_saver))
    store.dataSaver = String(localState.data_saver) === '1'
  }
  if (localState.banner_collapsed !== undefined) {
    localStorage.setItem('banner_collapsed', String(localState.banner_collapsed))
  }
}

async function doExport(scope) {
  statusMsg.value = ''
  const data = await exportSiteData(scope)
  if (!data) {
    statusError.value = true
    statusMsg.value = '导出失败，请检查网络连接或会话状态'
    return
  }
  data.local_state = collectLocalState()
  const day = new Date().toISOString().slice(0, 10)
  downloadJsonFile(data, `odysseia-${scope}-${day}.json`)
  statusError.value = false
  statusMsg.value = `已导出 ${scope} 备份文件`
}

async function onFileChange(e) {
  statusMsg.value = ''
  const file = e.target.files?.[0]
  if (!file) return
  selectedName.value = file.name
  try {
    const parsed = JSON.parse(await file.text())
    parsedPayload.value = parsed
    const d = parsed.data && typeof parsed.data === 'object' ? parsed.data : parsed
    const parts = [
      `书单 ${(d.booklists || d.booklist || []).length}`,
      `书单项 ${(d.booklist_items || d.booklist_item || []).length}`,
      `收藏 ${(d.user_collections || d.collections || d.user_collection || []).length}`,
      `关注 ${(d.thread_follows || d.follows || d.thread_follow || []).length}`,
      `偏好 ${(d.user_search_preferences || d.preferences ? (Array.isArray(d.user_search_preferences || d.preferences) ? (d.user_search_preferences || d.preferences).length : 1) : 0)}`,
      `Banner ${(d.banners || d.banner_items || d.banner_carousel || []).length}`,
    ]
    previewSummary.value = parts.join(' · ')
  } catch {
    parsedPayload.value = null
    previewSummary.value = ''
    statusError.value = true
    statusMsg.value = '无法解析 JSON 文件'
  }
}

async function doImport() {
  if (!parsedPayload.value) return
  importing.value = true
  statusMsg.value = ''
  const res = await importSiteData(parsedPayload.value, mode.value, remapOwner.value)
  importing.value = false
  if (res?.ok) {
    if (parsedPayload.value.local_state) restoreLocalState(parsedPayload.value.local_state)
    await Promise.all([store.refreshCollections(), store.refreshUnreadCount()])
    store.followNeedsRefresh = true
    statusError.value = false
    statusMsg.value = `导入完成：书单 ${res.counts.booklists}，书单项 ${res.counts.booklist_items}，收藏 ${res.counts.user_collections}，关注 ${res.counts.thread_follows}`
    store.showToast('数据导入成功')
  } else {
    statusError.value = true
    statusMsg.value = '导入失败，请检查文件格式'
  }
}
</script>
