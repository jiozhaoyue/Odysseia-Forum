<template>
  <Teleport to="body">
    <Transition name="modal">
      <div
        v-if="store.dataModalVisible"
        class="fixed inset-0 z-[100] bg-black/85 backdrop-blur-md flex items-center justify-center p-4"
        @click="store.dataModalVisible = false"
      >
        <Transition name="modal-card" appear>
          <div class="banner-application-content" @click.stop>
            <div class="banner-application-header">
              <h3 class="text-lg font-bold text-white flex items-center gap-2">
                <AppIcon name="sync" size-class="w-5 h-5 text-discord-primary" />
                数据导入 / 导出
              </h3>
              <button class="close-btn" aria-label="关闭" @click="store.dataModalVisible = false">
                <AppIcon name="close" size-class="w-5 h-5" />
              </button>
            </div>

            <div class="banner-rules-notice">
              <AppIcon name="info" size-class="w-4 h-4 flex-shrink-0" />
              <span>兼容 odysseia-backup-v2、原版 Odysseia-Forum v1 与 odysseia-crawler 书单。</span>
            </div>

            <div class="banner-application-form custom-scrollbar">
              <div class="form-section-title" style="margin-top: 0">导出 JSON 备份</div>
              <div class="grid gap-2 mb-4" :class="auth.isAdmin ? 'grid-cols-1 sm:grid-cols-3' : 'grid-cols-1 sm:grid-cols-2'">
                <button type="button" class="btn-cancel flex items-center justify-center gap-1.5" @click="doExport('personal')">
                  <AppIcon name="download" size-class="w-4 h-4" /> 个人数据
                </button>
                <button type="button" class="btn-cancel flex items-center justify-center gap-1.5" @click="doExport('booklists')">
                  <AppIcon name="download" size-class="w-4 h-4" /> 仅书单
                </button>
                <button v-if="auth.isAdmin" type="button" class="btn-submit justify-center" @click="doExport('all')">
                  <AppIcon name="download" size-class="w-4 h-4" /> 全站数据
                </button>
              </div>

              <div class="form-section-title">导入 JSON 备份</div>
              <div class="form-group">
                <input
                  ref="fileInput"
                  type="file"
                  accept=".json,application/json"
                  class="block w-full text-xs text-discord-muted file:mr-3 file:py-2 file:px-3 file:rounded-lg file:border-0 file:text-xs file:font-medium file:bg-[#202225] file:text-white hover:file:bg-discord-primary/40"
                  @change="onFileChange"
                >
              </div>

              <div class="flex flex-wrap gap-4 mb-4">
                <label class="form-check"><input v-model="mode" type="radio" value="merge"> 合并 (Merge)</label>
                <label class="form-check"><input v-model="mode" type="radio" value="replace"> 覆盖 (Replace)</label>
                <label class="form-check"><input v-model="remapOwner" type="checkbox"> 归入当前账号</label>
              </div>

              <div v-if="previewSummary" class="form-hint mb-3">
                已解析文件：{{ selectedName }} · {{ previewSummary }}
              </div>

              <Transition name="fade">
                <div v-if="statusMsg" :class="statusError ? 'form-error' : 'form-ok'">{{ statusMsg }}</div>
              </Transition>

              <div class="form-actions">
                <button type="button" class="btn-cancel" @click="store.dataModalVisible = false">关闭</button>
                <button type="button" class="btn-submit" :disabled="!parsedPayload || importing" @click="doImport">
                  {{ importing ? '导入中...' : '确认导入' }}
                </button>
              </div>
            </div>
          </div>
        </Transition>
      </div>
    </Transition>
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
  return {
    data_saver: localStorage.getItem('data_saver') || '0',
    banner_collapsed: localStorage.getItem('banner_collapsed') || 'false',
  }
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
    statusMsg.value = '导出失败，请检查权限或会话状态'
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
    statusMsg.value = '导入失败，请检查文件格式或权限'
  }
}
</script>
