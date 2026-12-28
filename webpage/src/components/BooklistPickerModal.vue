<template>
  <Teleport to="body">
    <div
      v-if="store.booklistPickerThread"
      class="fixed inset-0 z-50 bg-black/70 backdrop-blur-sm flex items-center justify-center p-4"
      @click.self="close"
    >
      <div class="bg-discord-sidebar rounded-2xl border border-white/10 w-full max-w-md overflow-hidden shadow-2xl">
        <div class="flex items-center justify-between px-5 py-4 border-b border-white/10">
          <div class="flex items-center gap-2 min-w-0">
            <AppIcon name="menu_book" size-class="w-4 h-4 text-discord-primary" />
            <h3 class="text-white font-bold text-sm truncate">加入书单</h3>
          </div>
          <button class="text-discord-muted hover:text-white" @click="close"><AppIcon name="close" /></button>
        </div>

        <div class="p-5 space-y-4">
          <p class="text-xs text-discord-muted line-clamp-2">{{ store.booklistPickerThread.title }}</p>
          <input v-model="comment" class="filter-input" placeholder="推荐语 / 备注（可选）">

          <div class="space-y-2 max-h-48 overflow-y-auto custom-scrollbar">
            <button
              v-for="bl in booklists"
              :key="bl.booklist_id"
              class="w-full text-left px-3 py-2.5 rounded-lg bg-discord-element hover:bg-discord-primary/20 border border-white/5 hover:border-discord-primary/40 flex items-center justify-between transition-colors"
              @click="pickBooklist(bl)"
            >
              <span class="text-sm text-white truncate">{{ bl.title }}</span>
              <span class="text-[11px] text-discord-muted flex-shrink-0">{{ bl.item_count }} 篇</span>
            </button>
            <p v-if="!booklists.length" class="text-xs text-discord-muted text-center py-4">还没有书单，可在下方快速新建。</p>
          </div>

          <form class="flex gap-2 pt-2 border-t border-white/10" @submit.prevent="quickCreate">
            <input v-model="newTitle" class="filter-input flex-1" placeholder="新书单名称...">
            <button type="submit" class="px-3 py-2 rounded-lg bg-discord-primary hover:bg-discord-hover text-white text-xs font-medium flex-shrink-0">新建并加入</button>
          </form>
        </div>
      </div>
    </div>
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
