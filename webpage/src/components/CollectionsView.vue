<template>
  <div class="space-y-4">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div class="flex items-center gap-2">
        <AppIcon name="star" size-class="w-5 h-5 text-yellow-400" />
        <h2 class="text-lg font-semibold text-white">我的收藏</h2>
      </div>
      <div class="text-xs text-discord-muted">共 {{ items.length }} 项</div>
    </div>

    <div class="flex gap-1 text-sm border-b border-white/10 pb-2">
      <button
        class="px-3 py-1.5 rounded-lg transition-colors"
        :class="filter === 'all' ? 'bg-discord-element text-white font-semibold' : 'text-discord-muted hover:text-gray-300 hover:bg-discord-element/50'"
        @click="filter = 'all'"
      >全部</button>
      <button
        class="px-3 py-1.5 rounded-lg transition-colors"
        :class="filter === '1' ? 'bg-discord-element text-white font-semibold' : 'text-discord-muted hover:text-gray-300 hover:bg-discord-element/50'"
        @click="filter = '1'"
      >帖子</button>
      <button
        class="px-3 py-1.5 rounded-lg transition-colors"
        :class="filter === '2' ? 'bg-discord-element text-white font-semibold' : 'text-discord-muted hover:text-gray-300 hover:bg-discord-element/50'"
        @click="filter = '2'"
      >书单</button>
    </div>

    <div v-if="filtered.length === 0" class="text-center py-16 text-discord-muted text-sm bg-[#202225]/60 rounded-xl border border-white/5">
      暂无收藏，点击任意帖子卡片的星标即可收藏并添加备注。
    </div>
    <div v-else class="divide-y divide-white/5 bg-[#202225] rounded-xl border border-white/5">
      <div
        v-for="item in filtered"
        :key="`${item.target_type}:${item.target_id}`"
        class="p-4 flex flex-col md:flex-row md:items-end justify-between gap-3"
      >
        <div class="min-w-0 flex-1 space-y-1.5">
          <div class="flex items-center gap-2">
            <span class="text-xs text-discord-muted flex-shrink-0">[{{ item.target_type === 2 ? '书单' : '帖子' }}]</span>
            <button
              class="text-sm font-semibold text-white hover:text-discord-primary text-left truncate"
              @click="openTarget(item)"
            >
              {{ item.thread?.title || item.booklist?.title || `ID: ${item.target_id}` }}
            </button>
          </div>
          <div class="flex flex-wrap items-center gap-2">
            <input v-model="item.note" placeholder="添加个人备注..." class="filter-input flex-1 min-w-[160px] py-1.5 text-xs">
            <button class="btn-submit py-1.5 px-3 text-xs" @click="saveNote(item)">保存备注</button>
          </div>
        </div>
        <button class="text-xs text-discord-red hover:underline flex-shrink-0 md:pb-2" @click="removeItem(item)">取消收藏</button>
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
