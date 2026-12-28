<template>
  <div class="space-y-4">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div class="flex items-center gap-2">
        <AppIcon name="star" size-class="w-5 h-5 text-yellow-400" />
        <h2 class="text-lg font-semibold text-white">我的收藏</h2>
      </div>
      <div class="text-xs text-discord-muted bg-discord-element/50 px-3 py-1 rounded-full">
        共 {{ items.length }} 项
      </div>
    </div>

    <div class="flex gap-2 text-xs border-b border-white/10 pb-2">
      <button
        class="px-3 py-1.5 rounded-lg"
        :class="filter === 'all' ? 'bg-discord-primary text-white' : 'text-discord-muted hover:text-white hover:bg-white/5'"
        @click="filter = 'all'"
      >全部</button>
      <button
        class="px-3 py-1.5 rounded-lg"
        :class="filter === '1' ? 'bg-discord-primary text-white' : 'text-discord-muted hover:text-white hover:bg-white/5'"
        @click="filter = '1'"
      >帖子</button>
      <button
        class="px-3 py-1.5 rounded-lg"
        :class="filter === '2' ? 'bg-discord-primary text-white' : 'text-discord-muted hover:text-white hover:bg-white/5'"
        @click="filter = '2'"
      >书单</button>
    </div>

    <div v-if="filtered.length === 0" class="text-center py-16 text-discord-muted text-sm bg-discord-sidebar/50 rounded-xl border border-white/5">
      暂无收藏，点击任意帖子卡片的星标即可收藏并添加备注。
    </div>
    <div v-else class="space-y-3">
      <div
        v-for="item in filtered"
        :key="`${item.target_type}:${item.target_id}`"
        class="bg-discord-sidebar rounded-xl border border-white/10 p-4 flex flex-col md:flex-row md:items-center justify-between gap-3"
      >
        <div class="min-w-0 flex-1 space-y-1.5">
          <div class="flex items-center gap-2">
            <span class="text-[10px] px-1.5 py-0.5 rounded bg-discord-element text-discord-muted">
              {{ item.target_type === 2 ? '书单' : '帖子' }}
            </span>
            <button
              class="text-sm font-semibold text-white hover:text-discord-primary text-left truncate"
              @click="openTarget(item)"
            >
              {{ item.thread?.title || item.booklist?.title || `ID: ${item.target_id}` }}
            </button>
          </div>
          <div class="flex flex-wrap items-center gap-2">
            <input
              v-model="item.note"
              placeholder="添加个人备注..."
              class="bg-discord-element text-xs text-gray-200 rounded-lg px-2.5 py-1 border border-white/10 flex-1 min-w-[160px]"
            >
            <button
              class="px-2.5 py-1 rounded-lg text-xs bg-discord-primary/80 hover:bg-discord-primary text-white"
              @click="saveNote(item)"
            >保存备注</button>
          </div>
        </div>
        <button
          class="px-3 py-1.5 rounded-lg text-xs bg-discord-red/20 hover:bg-discord-red text-discord-red hover:text-white transition-colors flex-shrink-0"
          @click="removeItem(item)"
        >取消收藏</button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import AppIcon from './AppIcon.vue'
import { useAppStore } from '../stores/app'
import { getCollections, upsertCollection, removeCollection } from '../api'

const store = useAppStore()
const items = ref([])
const filter = ref('all')

const filtered = computed(() => {
  if (filter.value === 'all') return items.value
  return items.value.filter((i) => String(i.target_type) === filter.value)
})

async function load() {
  const data = await getCollections()
  items.value = data?.items || []
  await store.refreshCollections()
}

function openTarget(item) {
  if (item.target_type === 1 && item.thread) {
    store.openDetail(item.thread)
  } else if (item.target_type === 2) {
    store.switchView('booklists')
  }
}

async function saveNote(item) {
  const res = await upsertCollection(item.target_type, item.target_id, item.note || '')
  if (res) store.showToast('备注已保存')
}

async function removeItem(item) {
  await removeCollection(item.target_type, item.target_id)
  items.value = items.value.filter((x) => !(x.target_type === item.target_type && x.target_id === item.target_id))
  await store.refreshCollections()
  store.showToast('已取消收藏')
}

onMounted(load)
</script>
