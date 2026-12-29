<template>
  <Teleport to="body">
    <Transition name="modal">
      <div
        v-if="store.booklistPickerThread"
        class="fixed inset-0 z-[100] bg-black/85 backdrop-blur-md flex items-center justify-center p-4"
        @click="close"
      >
        <Transition name="modal-card" appear>
          <div class="banner-application-content" @click.stop>
            <div class="banner-application-header">
              <h3 class="text-lg font-bold text-white flex items-center gap-2">
                <AppIcon name="menu_book" size-class="w-5 h-5 text-discord-primary" />
                加入书单
              </h3>
              <button class="close-btn" aria-label="关闭" @click="close">
                <AppIcon name="close" size-class="w-5 h-5" />
              </button>
            </div>

            <div class="banner-application-form custom-scrollbar">
              <p class="form-hint mb-3 line-clamp-2">{{ store.booklistPickerThread.title }}</p>
              <div class="form-group">
                <input v-model="comment" type="text" placeholder="推荐语 / 备注（可选）">
              </div>

              <div class="divide-y divide-white/5 max-h-48 overflow-y-auto custom-scrollbar mb-4">
                <button
                  v-for="bl in booklists"
                  :key="bl.booklist_id"
                  type="button"
                  class="w-full text-left px-2 py-2.5 hover:bg-white/5 flex items-center justify-between transition-colors rounded"
                  @click="pickBooklist(bl)"
                >
                  <span class="text-sm text-white truncate">{{ bl.title }}</span>
                  <span class="text-xs text-discord-muted flex-shrink-0">{{ bl.item_count }} 篇</span>
                </button>
                <p v-if="!booklists.length" class="form-hint text-center py-4">还没有书单，可在下方快速新建。</p>
              </div>

              <form class="flex gap-2 pt-3 border-t border-white/10" @submit.prevent="quickCreate">
                <input v-model="newTitle" class="filter-input flex-1" placeholder="新书单名称...">
                <button type="submit" class="btn-submit flex-shrink-0">新建并加入</button>
              </form>
            </div>
          </div>
        </Transition>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup>
import { ref, watch } from 'vue'
import AppIcon from './AppIcon.vue'
import { useAppStore } from '../stores/app'
import { listMyBooklists, createBooklist, addBooklistItems } from '../api'

const store = useAppStore()
const booklists = ref([])
const comment = ref('')
const newTitle = ref('')

watch(() => store.booklistPickerThread, async (thread) => {
  if (thread) {
    comment.value = ''
    newTitle.value = ''
    const res = await listMyBooklists()
    booklists.value = res?.items || []
    store.myBooklists = booklists.value
  }
})

function close() {
  store.booklistPickerThread = null
}

async function pickBooklist(bl) {
  const thread = store.booklistPickerThread
  if (!thread) return
  const res = await addBooklistItems(bl.booklist_id, [{ thread_id: String(thread.thread_id), comment: comment.value || null }])
  if (res) {
    store.showToast(`已加入书单「${bl.title}」`)
    close()
  }
}

async function quickCreate() {
  if (!newTitle.value.trim()) return
  const created = await createBooklist({ title: newTitle.value.trim(), is_public: false, display_type: 1 })
  if (created) await pickBooklist(created)
}
</script>
