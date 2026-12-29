<template>
  <Teleport to="body">
    <div
      v-if="store.prefsModalVisible"
      class="fixed inset-0 z-50 bg-black/70 backdrop-blur-sm flex items-center justify-center p-4"
      @click.self="store.prefsModalVisible = false"
    >
      <div class="bg-discord-sidebar rounded-2xl border border-white/10 w-full max-w-lg overflow-hidden shadow-2xl">
        <div class="flex items-center justify-between px-5 py-4 border-b border-white/10">
          <div class="flex items-center gap-2">
            <AppIcon name="settings" size-class="w-4 h-4 text-discord-primary" />
            <h3 class="text-white font-bold text-base">搜索偏好设置</h3>
          </div>
          <button class="text-discord-muted hover:text-white p-1" aria-label="关闭" @click="store.prefsModalVisible = false"><AppIcon name="close" /></button>
        </div>

        <form class="p-5 space-y-4 max-h-[65vh] overflow-y-auto custom-scrollbar text-xs" @submit.prevent="save">
          <div class="grid grid-cols-2 gap-3">
            <div>
              <label class="block text-discord-muted mb-1">默认排序</label>
              <select v-model="form.sort_method" class="filter-input">
                <option value="comprehensive">综合排序</option>
                <option value="last_active">最近活跃</option>
                <option value="created_at">最新发布</option>
                <option value="reaction_count">点赞最多</option>
                <option value="reply_count">回复最多</option>
              </select>
            </div>
            <div>
              <label class="block text-discord-muted mb-1">每页数量</label>
              <input v-model.number="form.results_per_page" type="number" min="5" max="100" class="filter-input">
            </div>
          </div>

          <div>
            <label class="block text-discord-muted mb-1">图片预览模式</label>
            <select v-model="form.preview_image_mode" class="filter-input">
              <option value="thumbnail">缩略图</option>
              <option value="full">完整图</option>
              <option value="none">省流（不显示图片）</option>
            </select>
          </div>

          <div>
            <label class="block text-discord-muted mb-1">默认包含标签（逗号分隔）</label>
            <input v-model="includeTagsText" class="filter-input" placeholder="例如：纯爱,奇幻">
          </div>

          <div>
            <label class="block text-discord-muted mb-1">默认排除标签（逗号分隔）</label>
            <input v-model="excludeTagsText" class="filter-input" placeholder="例如：已失效">
          </div>

          <div>
            <label class="block text-discord-muted mb-1">默认包含关键词</label>
            <input v-model="form.include_keywords" class="filter-input">
          </div>

          <div>
            <label class="block text-discord-muted mb-1">默认排除关键词</label>
            <input v-model="form.exclude_keywords" class="filter-input">
          </div>

          <div class="flex justify-end gap-2 pt-2 border-t border-white/10">
            <button type="button" class="px-4 py-2 rounded-lg bg-discord-element text-discord-muted hover:text-white" @click="applyToCurrent">应用到当前搜索</button>
            <button type="submit" class="px-4 py-2 rounded-lg bg-discord-primary hover:bg-discord-hover text-white font-medium">保存偏好</button>
          </div>
        </form>
      </div>
    </div>
  </Teleport>
</template>

<script setup>
import { ref, reactive, watch } from 'vue'
import AppIcon from './AppIcon.vue'
import { useAppStore } from '../stores/app'
import { getPreferences, savePreferences } from '../api'

const store = useAppStore()
const form = reactive({
  sort_method: 'comprehensive',
  results_per_page: 24,
  preview_image_mode: 'thumbnail',
  include_keywords: '',
  exclude_keywords: '',
})
const includeTagsText = ref('')
const excludeTagsText = ref('')

watch(() => store.prefsModalVisible, async (visible) => {
  if (!visible) return
  const p = await getPreferences()
  if (p) {
    form.sort_method = p.sort_method || store.runtimeConfig?.default_sort_method || 'comprehensive'
    form.results_per_page = Number(p.results_per_page || store.defaultPageSize)
    form.preview_image_mode = p.preview_image_mode || 'thumbnail'
    form.include_keywords = p.include_keywords || ''
    form.exclude_keywords = p.exclude_keywords || ''
    includeTagsText.value = (p.include_tags || []).join(',')
    excludeTagsText.value = (p.exclude_tags || []).join(',')
  }
})

function splitCsv(text) {
  return String(text || '').split(',').map((s) => s.trim()).filter(Boolean)
}

function applyToCurrent() {
  store.sortMethod = form.sort_method
  store.includedTags = new Set(splitCsv(includeTagsText.value))
  store.excludedTags = new Set(splitCsv(excludeTagsText.value))
  if (form.include_keywords) store.query = form.include_keywords
  store.prefsModalVisible = false
  store.switchView('search')
}

async function save() {
  const payload = {
    ...form,
    include_tags: splitCsv(includeTagsText.value),
    exclude_tags: splitCsv(excludeTagsText.value),
  }
  const saved = await savePreferences(payload)
  if (saved) {
    store.preferences = saved
    if (saved.preview_image_mode === 'none' && !store.dataSaver) store.toggleDataSaver()
    store.showToast('偏好设置已保存到云端')
    store.prefsModalVisible = false
  }
}
</script>
