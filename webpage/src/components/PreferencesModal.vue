<template>
  <Teleport to="body">
    <Transition name="modal">
      <div
        v-if="store.prefsModalVisible"
        class="fixed inset-0 z-[100] bg-black/85 backdrop-blur-md flex items-center justify-center p-4"
        @click="store.prefsModalVisible = false"
      >
        <Transition name="modal-card" appear>
          <div class="banner-application-content" @click.stop>
            <div class="banner-application-header">
              <h3 class="text-lg font-bold text-white flex items-center gap-2">
                <AppIcon name="settings" size-class="w-5 h-5 text-discord-primary" />
                搜索偏好设置
              </h3>
              <button class="close-btn" aria-label="关闭" @click="store.prefsModalVisible = false">
                <AppIcon name="close" size-class="w-5 h-5" />
              </button>
            </div>

            <form class="banner-application-form custom-scrollbar" @submit.prevent="save">
              <div class="grid grid-cols-2 gap-3">
                <div class="form-group">
                  <label>默认排序</label>
                  <select v-model="form.sort_method">
                    <option value="comprehensive">综合排序</option>
                    <option value="last_active">最近活跃</option>
                    <option value="created_at">最新发布</option>
                    <option value="reaction_count">点赞最多</option>
                    <option value="reply_count">回复最多</option>
                  </select>
                </div>
                <div class="form-group">
                  <label>每页数量</label>
                  <input v-model.number="form.results_per_page" type="number" min="5" max="100">
                </div>
              </div>

              <div class="form-group">
                <label>图片预览模式</label>
                <select v-model="form.preview_image_mode">
                  <option value="thumbnail">缩略图</option>
                  <option value="full">完整图</option>
                  <option value="none">省流（不显示图片）</option>
                </select>
              </div>

              <div class="form-group">
                <label>默认包含标签</label>
                <input v-model="includeTagsText" type="text" placeholder="逗号分隔，例如：纯爱,奇幻">
              </div>

              <div class="form-group">
                <label>默认排除标签</label>
                <input v-model="excludeTagsText" type="text" placeholder="逗号分隔，例如：已失效">
              </div>

              <div class="form-group">
                <label>默认包含关键词</label>
                <input v-model="form.include_keywords" type="text">
              </div>

              <div class="form-group">
                <label>默认排除关键词</label>
                <input v-model="form.exclude_keywords" type="text">
              </div>

              <div class="form-actions">
                <button type="button" class="btn-cancel" @click="applyToCurrent">应用到当前搜索</button>
                <button type="submit" class="btn-submit">保存偏好</button>
              </div>
            </form>
          </div>
        </Transition>
      </div>
    </Transition>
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
    store.showToast('偏好设置已保存')
    store.prefsModalVisible = false
  }
}
</script>
