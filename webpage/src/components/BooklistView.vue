<template>
  <div class="space-y-5">
    <!-- Header -->
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div class="flex items-center gap-2">
        <AppIcon name="menu_book" size-class="w-5 h-5 text-discord-primary" />
        <h2 class="text-lg font-semibold text-white">书单管理</h2>
      </div>
      <div class="flex items-center gap-2">
        <button
          class="px-3 py-1.5 rounded-lg text-xs font-medium bg-discord-element hover:bg-white/10 text-discord-muted hover:text-white border border-white/10 flex items-center gap-1.5 transition-colors"
          @click="exportAllBooklists"
        >
          <AppIcon name="download" size-class="w-3.5 h-3.5" />
          导出书单
        </button>
        <button
          class="px-3 py-1.5 rounded-lg text-xs font-medium bg-discord-primary hover:bg-discord-hover text-white flex items-center gap-1.5 transition-colors"
          @click="openCreate"
        >
          <AppIcon name="add" size-class="w-3.5 h-3.5" />
          新建书单
        </button>
      </div>
    </div>

    <!-- Tabs -->
    <div class="flex items-center gap-2 border-b border-white/10 pb-2 text-xs">
      <button
        class="px-3 py-1.5 rounded-lg font-medium transition-colors"
        :class="tab === 'my' ? 'bg-discord-primary text-white' : 'text-discord-muted hover:text-white hover:bg-white/5'"
        @click="switchTab('my')"
      >我的书单 ({{ myBooklists.length }})</button>
      <button
        class="px-3 py-1.5 rounded-lg font-medium transition-colors"
        :class="tab === 'collected' ? 'bg-discord-primary text-white' : 'text-discord-muted hover:text-white hover:bg-white/5'"
        @click="switchTab('collected')"
      >收藏的书单</button>
      <button
        class="px-3 py-1.5 rounded-lg font-medium transition-colors"
        :class="tab === 'public' ? 'bg-discord-primary text-white' : 'text-discord-muted hover:text-white hover:bg-white/5'"
        @click="switchTab('public')"
      >公开书单</button>
    </div>

    <!-- Detail View -->
    <div v-if="activeBooklist" class="space-y-4">
      <div class="bg-discord-sidebar rounded-xl border border-white/10 p-4 flex flex-wrap items-start justify-between gap-4">
        <div class="min-w-0 flex-1">
          <button class="text-xs text-discord-primary hover:text-white flex items-center gap-1 mb-2" @click="activeBooklist = null">
            <AppIcon name="chevron_left" size-class="w-3.5 h-3.5" /> 返回列表
          </button>
          <h3 class="text-base font-bold text-white">{{ activeBooklist.title }}</h3>
          <p v-if="activeBooklist.description" class="text-xs text-discord-muted mt-1">{{ activeBooklist.description }}</p>
          <div class="flex flex-wrap gap-3 text-[11px] text-discord-muted mt-2">
            <span>{{ activeBooklist.item_count }} 篇帖子</span>
            <span>{{ activeBooklist.is_public ? '公开' : '私有' }}</span>
            <span>排序：{{ Number(activeBooklist.display_type) === 2 ? '自定义顺序' : '加入时间倒序' }}</span>
          </div>
        </div>
        <div class="flex flex-wrap gap-2">
          <button
            class="px-3 py-1.5 rounded-lg text-xs bg-discord-element hover:bg-white/10 text-gray-200 border border-white/10 flex items-center gap-1"
            @click="exportSingleBooklist(activeBooklist)"
          >
            <AppIcon name="download" size-class="w-3.5 h-3.5" /> 导出
          </button>
          <button
            class="px-3 py-1.5 rounded-lg text-xs bg-discord-element hover:bg-white/10 text-gray-200 border border-white/10"
            @click="openEdit(activeBooklist)"
          >编辑</button>
          <button
            class="px-3 py-1.5 rounded-lg text-xs bg-discord-red/20 hover:bg-discord-red text-discord-red hover:text-white border border-discord-red/30 transition-colors"
            @click="handleDelete(activeBooklist)"
          >删除</button>
        </div>
      </div>

      <div v-if="detailItems.length === 0" class="text-center py-12 text-discord-muted text-sm bg-discord-sidebar/50 rounded-xl border border-white/5">
        书单暂无帖子，可在搜索结果的卡片或详情页点击「加入书单」。
      </div>
      <div v-else class="space-y-3">
        <div
          v-for="item in detailItems"
          :key="item.item_id"
          class="bg-discord-sidebar rounded-xl border border-white/10 p-4 flex flex-col md:flex-row md:items-center justify-between gap-3"
        >
          <div class="min-w-0 flex-1 space-y-1.5">
            <div class="flex items-center gap-2">
              <button class="text-sm font-semibold text-white hover:text-discord-primary text-left truncate" @click="store.openDetail(item)">
                {{ item.title }}
              </button>
            </div>
            <p v-if="item.first_message_excerpt" class="text-xs text-discord-muted line-clamp-2">{{ item.first_message_excerpt }}</p>
            <div class="flex flex-wrap items-center gap-2 pt-1">
              <input
                v-model="item.comment"
                placeholder="推荐语 / 备注..."
                class="bg-discord-element text-xs text-gray-200 rounded-lg px-2.5 py-1 border border-white/10 flex-1 min-w-[160px]"
              >
              <input
                v-model.number="item.display_order"
                type="number"
                title="排序权重（越小越靠前）"
                class="bg-discord-element text-xs text-gray-200 rounded-lg px-2 py-1 border border-white/10 w-20"
              >
              <button
                class="px-2.5 py-1 rounded-lg text-xs bg-discord-primary/80 hover:bg-discord-primary text-white"
                @click="saveItem(item)"
              >保存</button>
            </div>
          </div>
          <div class="flex items-center gap-2 flex-shrink-0">
            <a :href="getPostLinks(item, 'search').webLink" target="_blank" rel="noopener noreferrer" class="px-2.5 py-1.5 rounded-lg text-xs bg-discord-element hover:bg-white/10 text-gray-200 border border-white/10">WEB</a>
            <button
              class="px-2.5 py-1.5 rounded-lg text-xs bg-discord-red/20 hover:bg-discord-red text-discord-red hover:text-white transition-colors"
              @click="removeItem(item)"
            >移出</button>
          </div>
        </div>
      </div>
    </div>

    <!-- List View -->
    <div v-else>
      <div v-if="displayedBooklists.length === 0" class="text-center py-16 text-discord-muted text-sm bg-discord-sidebar/50 rounded-xl border border-white/5">
        暂无书单，点击右上角「新建书单」或通过「数据导入/导出」导入原版书单备份。
      </div>
      <div v-else class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
        <div
          v-for="bl in displayedBooklists"
          :key="bl.booklist_id"
          class="bg-discord-sidebar rounded-xl border border-white/10 hover:border-discord-primary/50 p-4 flex flex-col gap-2 cursor-pointer transition-colors"
          @click="openBooklist(bl)"
        >
          <div class="flex items-start justify-between gap-2">
            <h3 class="text-sm font-bold text-white line-clamp-1">{{ bl.title }}</h3>
            <span class="text-[10px] px-1.5 py-0.5 rounded bg-discord-element text-discord-muted flex-shrink-0">
              {{ bl.is_public ? '公开' : '私有' }}
            </span>
          </div>
          <p class="text-xs text-discord-muted line-clamp-2 min-h-[2.5rem]">{{ bl.description || '暂无简介' }}</p>
          <div class="mt-auto pt-2 border-t border-white/5 flex items-center justify-between text-[11px] text-discord-muted">
            <span>{{ bl.item_count }} 篇 · 收藏 {{ bl.collection_count }}</span>
            <button
              class="px-2 py-0.5 rounded hover:bg-white/10 transition-colors"
              :class="bl.collected_flag ? 'text-yellow-400' : 'text-discord-muted'"
              @click.stop="toggleCollect(bl)"
            >{{ bl.collected_flag ? '已收藏' : '收藏' }}</button>
          </div>
        </div>
      </div>
    </div>

    <!-- Create/Edit Modal -->
    <Teleport to="body">
      <div v-if="formVisible" class="fixed inset-0 z-50 bg-black/70 backdrop-blur-sm flex items-center justify-center p-4" @click.self="formVisible = false">
        <div class="bg-discord-sidebar rounded-2xl border border-white/10 w-full max-w-md overflow-hidden shadow-2xl">
          <div class="flex items-center justify-between px-5 py-4 border-b border-white/10">
            <h3 class="text-white font-bold text-base">{{ editingId ? '编辑书单' : '新建书单' }}</h3>
            <button class="text-discord-muted hover:text-white" @click="formVisible = false"><AppIcon name="close" /></button>
          </div>
          <form class="p-5 space-y-4" @submit.prevent="submitForm">
            <div>
              <label class="block text-xs text-discord-muted mb-1">标题</label>
              <input v-model="form.title" required class="filter-input" placeholder="输入书单标题">
            </div>
            <div>
              <label class="block text-xs text-discord-muted mb-1">简介</label>
              <textarea v-model="form.description" rows="3" class="filter-input" placeholder="可选简介" />
            </div>
            <div class="grid grid-cols-2 gap-3">
              <div>
                <label class="block text-xs text-discord-muted mb-1">排序方式</label>
                <select v-model.number="form.display_type" class="filter-input">
                  <option :value="1">加入时间倒序</option>
                  <option :value="2">自定义权重</option>
                </select>
              </div>
              <label class="flex items-center gap-2 text-xs text-gray-200 mt-5 cursor-pointer">
                <input v-model="form.is_public" type="checkbox" class="rounded">
                公开书单
              </label>
            </div>
            <div class="flex justify-end gap-2 pt-2">
              <button type="button" class="px-4 py-2 text-xs rounded-lg bg-discord-element text-discord-muted hover:text-white" @click="formVisible = false">取消</button>
              <button type="submit" class="px-4 py-2 text-xs rounded-lg bg-discord-primary hover:bg-discord-hover text-white font-medium">保存</button>
            </div>
          </form>
        </div>
      </div>
    </Teleport>
  </div>
</template>

<script setup>
import { ref, reactive, computed, onMounted } from 'vue'
import AppIcon from './AppIcon.vue'
import { useAppStore } from '../stores/app'
import {
  listMyBooklists,
  listPublicBooklists,
  createBooklist,
  updateBooklist,
  deleteBooklist,
  getBooklistItems,
  updateBooklistItem,
  removeBooklistItems,
  upsertCollection,
  removeCollection,
  exportSiteData,
} from '../api'
import { downloadJsonFile, getPostLinks } from '../utils'

const store = useAppStore()
const tab = ref('my')
const myBooklists = ref([])
const collectedBooklists = ref([])
const publicBooklists = ref([])
const activeBooklist = ref(null)
const detailItems = ref([])
const formVisible = ref(false)
const editingId = ref(null)
const form = reactive({ title: '', description: '', is_public: false, display_type: 1 })

const displayedBooklists = computed(() => {
  if (tab.value === 'collected') return collectedBooklists.value
  if (tab.value === 'public') return publicBooklists.value
  return myBooklists.value
})

async function loadAll() {
  const [mine, col, pub] = await Promise.all([
    listMyBooklists(),
    listPublicBooklists('', true),
    listPublicBooklists('', false),
  ])
  myBooklists.value = mine?.items || []
  collectedBooklists.value = col?.items || []
  publicBooklists.value = pub?.items || []
  store.myBooklists = myBooklists.value
}

function switchTab(next) {
  tab.value = next
  activeBooklist.value = null
}

async function openBooklist(bl) {
  activeBooklist.value = bl
  const data = await getBooklistItems(bl.booklist_id)
  detailItems.value = data?.items || []
  if (data?.booklist) activeBooklist.value = data.booklist
}

function openCreate() {
  editingId.value = null
  form.title = ''
  form.description = ''
  form.is_public = false
  form.display_type = 1
  formVisible.value = true
}

function openEdit(bl) {
  editingId.value = bl.booklist_id
  form.title = bl.title
  form.description = bl.description || ''
  form.is_public = !!bl.is_public
  form.display_type = Number(bl.display_type || 1)
  formVisible.value = true
}

async function submitForm() {
  if (!form.title.trim()) return
  if (editingId.value) {
    const updated = await updateBooklist(editingId.value, { ...form })
    if (updated) {
      activeBooklist.value = updated
      store.showToast('书单已更新')
    }
  } else {
    const created = await createBooklist({ ...form })
    if (created) store.showToast('书单已创建')
  }
  formVisible.value = false
  await loadAll()
}

async function handleDelete(bl) {
  const ok = await deleteBooklist(bl.booklist_id)
  if (ok) {
    store.showToast('书单已删除')
    activeBooklist.value = null
    await loadAll()
  }
}

async function saveItem(item) {
  const res = await updateBooklistItem(item.item_id, {
    comment: item.comment || '',
    display_order: Number(item.display_order || 0),
  })
  if (res) store.showToast('推荐语与排序已保存')
}

async function removeItem(item) {
  if (!activeBooklist.value) return
  const res = await removeBooklistItems(activeBooklist.value.booklist_id, [item.thread_id])
  if (res) {
    detailItems.value = detailItems.value.filter((x) => x.thread_id !== item.thread_id)
    activeBooklist.value.item_count = Math.max(0, (activeBooklist.value.item_count || 1) - 1)
    store.showToast('已从书单移出')
    await loadAll()
  }
}

async function toggleCollect(bl) {
  if (bl.collected_flag) {
    await removeCollection(2, bl.booklist_id)
    bl.collected_flag = false
    bl.collection_count = Math.max(0, (bl.collection_count || 1) - 1)
    store.showToast('已取消收藏书单')
  } else {
    await upsertCollection(2, bl.booklist_id)
    bl.collected_flag = true
    bl.collection_count = (bl.collection_count || 0) + 1
    store.showToast('已收藏书单')
  }
  await loadAll()
}

async function exportAllBooklists() {
  const data = await exportSiteData('booklists')
  if (data) downloadJsonFile(data, `odysseia-booklists-${new Date().toISOString().slice(0, 10)}.json`)
}

function exportSingleBooklist(bl) {
  const payload = {
    format: 'odysseia-backup-v2',
    compatible_with: ['odysseia-backup-v2', 'odysseia-forum-v1', 'odysseia-crawler-v2'],
    exported_at: new Date().toISOString(),
    scope: 'booklists',
    data: {
      booklists: [bl],
      booklist_items: detailItems.value.map((it) => ({
        item_id: it.item_id,
        booklist_id: bl.booklist_id,
        thread_id: it.thread_id,
        comment: it.comment,
        display_order: it.display_order,
        added_at: it.added_at,
      })),
    },
  }
  downloadJsonFile(payload, `booklist-${bl.title.replace(/[^\w\u4e00-\u9fa5-]+/g, '_')}.json`)
}

onMounted(loadAll)
</script>
