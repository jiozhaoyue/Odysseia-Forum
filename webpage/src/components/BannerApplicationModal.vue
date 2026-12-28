<template>
  <Teleport to="body">
    <Transition name="modal">
      <div
        v-if="visible"
        class="fixed inset-0 z-[100] bg-black/85 backdrop-blur-md flex items-center justify-center"
        @click="$emit('close')"
      >
        <Transition name="modal-card" appear>
          <div class="banner-application-content" @click.stop>
            <div class="banner-application-header">
              <h3 class="text-lg font-bold text-white flex items-center gap-2">
                <AppIcon name="add_photo_alternate" size-class="w-5 h-5 text-discord-primary" />
                添加 Banner 展示位
              </h3>
              <button class="close-btn" @click="$emit('close')">
                <AppIcon name="close" size-class="w-5 h-5" />
              </button>
            </div>

            <form class="banner-application-form" @submit.prevent="handleSubmit">
              <div class="form-group">
                <label>
                  <AppIcon name="tag" size-class="w-3.5 h-3.5" />
                  帖子ID <span class="text-discord-red">*</span>
                </label>
                <input v-model="threadId" type="text" placeholder="请输入帖子的Thread ID（纯数字）" required pattern="\d{1,25}">
              </div>
              <div class="form-group">
                <label>
                  <AppIcon name="image" size-class="w-3.5 h-3.5" />
                  封面图链接 <span class="text-discord-red">*</span>
                </label>
                <input v-model="coverUrl" type="url" placeholder="https://..." required>
                <span class="form-hint">推荐尺寸 16:9，支持 JPG/PNG/WebP</span>
              </div>
              <div class="form-group">
                <label>
                  <AppIcon name="visibility" size-class="w-3.5 h-3.5" />
                  展示范围 <span class="text-discord-red">*</span>
                </label>
                <select v-model="scope" required>
                  <option value="">请选择展示范围</option>
                  <option value="global">全频道</option>
                  <option v-for="ch in store.channels" :key="ch.id" :value="ch.id">
                    {{ ch.name }}
                  </option>
                </select>
              </div>

              <Transition name="fade">
                <div v-if="error" class="form-error">{{ error }}</div>
              </Transition>

              <div class="form-actions">
                <button type="button" class="btn-cancel" @click="$emit('close')">取消</button>
                <button type="submit" class="btn-submit" :disabled="submitting">
                  <AppIcon v-if="submitting" name="progress_activity" size-class="w-4 h-4 animate-spin" />
                  <AppIcon v-else name="send" size-class="w-4 h-4" />
                  {{ submitting ? '提交中...' : '提交' }}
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
import { ref } from 'vue'
import AppIcon from './AppIcon.vue'
import { submitBannerApplication } from '../api'
import { useAppStore } from '../stores/app'

defineProps({ visible: Boolean })
const emit = defineEmits(['close'])

const store = useAppStore()
const threadId = ref('')
const coverUrl = ref('')
const scope = ref('')
const error = ref('')
const submitting = ref(false)

async function handleSubmit() {
  error.value = ''
  if (!threadId.value || !coverUrl.value || !scope.value) {
    error.value = '请填写所有必填字段'
    return
  }
  if (!/^\d{1,25}$/.test(threadId.value)) {
    error.value = '帖子ID必须是纯数字'
    return
  }
  if (!coverUrl.value.startsWith('http://') && !coverUrl.value.startsWith('https://')) {
    error.value = '封面图链接必须以http://或https://开头'
    return
  }

  submitting.value = true
  try {
    const res = await submitBannerApplication({
      thread_id: threadId.value,
      cover_image_url: coverUrl.value,
      target_scope: scope.value,
    })
    if (res?.success) {
      store.showToast('Banner 已添加')
      await store.loadBanners()
      threadId.value = ''
      coverUrl.value = ''
      scope.value = ''
      emit('close')
    } else {
      error.value = res?.message || '提交失败，请重试'
    }
  } catch {
    error.value = '网络错误，请重试'
  } finally {
    submitting.value = false
  }
}
</script>
