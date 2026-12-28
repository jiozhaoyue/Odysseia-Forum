<template>
  <header class="bg-discord-sidebar/95 backdrop-blur-md border-b border-white/5 p-3 md:p-4 shadow-sm z-20 sticky top-0">
    <div class="flex flex-col gap-3">
      <!-- Search row -->
      <div class="flex gap-2 items-center">
        <button
          class="md:hidden p-2 text-discord-muted hover:text-white -ml-1 rounded-lg hover:bg-white/5 transition-colors flex-shrink-0"
          @click="store.toggleSidebar(true)"
          aria-label="打开菜单"
        >
          <AppIcon name="menu" size-class="w-5 h-5" />
        </button>
        <div class="relative flex-1 min-w-0">
          <input
            v-model="store.query"
            class="w-full bg-discord-element/80 text-white placeholder-discord-muted rounded-lg px-4 py-2.5 pl-10 focus:outline-none focus:ring-2 focus:ring-discord-primary/50 transition-all text-sm border border-white/5 focus:border-discord-primary/30"
            placeholder="搜索关键词或 author:作者名..."
            type="text"
            @input="onInput"
            @keydown.enter="onSearch"
          >
          <span class="absolute left-3 top-2.5 text-discord-muted pointer-events-none">
            <AppIcon name="search" size-class="w-[18px] h-[18px]" />
          </span>
        </div>
        <button
          class="bg-discord-primary hover:bg-discord-hover text-white px-4 md:px-5 py-2.5 rounded-lg font-medium transition-all text-sm shadow-md shadow-discord-primary/20 active:scale-95 flex-shrink-0"
          @click="onSearch"
        >
          搜索
        </button>
      </div>

      <!-- Filter row -->
      <div class="flex items-center gap-2 overflow-x-auto pb-0.5 hide-scrollbar text-xs md:text-sm">
        <button
          class="flex items-center gap-1.5 px-3 py-2 rounded-lg flex-shrink-0 border transition-colors"
          :class="store.hasAdvancedFilters
            ? 'bg-discord-primary/15 border-discord-primary/40 text-discord-primary'
            : 'bg-discord-element/60 border-white/5 text-discord-muted hover:text-white hover:border-white/15'"
          @click="store.advancedFilterVisible = true"
        >
          <AppIcon name="tune" size-class="w-4 h-4" />
          <span>高级筛选</span>
          <span
            v-if="store.hasAdvancedFilters"
            class="w-1.5 h-1.5 rounded-full bg-discord-primary flex-shrink-0"
          />
        </button>
        <div class="sort-select-wrapper flex-shrink-0">
          <AppIcon name="sort" size-class="w-4 h-4 text-discord-muted" />
          <select v-model="store.sortMethod" class="sort-select" @change="store.executeSearch()">
            <option value="comprehensive">综合排序</option>
            <option value="last_active">最近活跃</option>
            <option value="created_at">最新发布</option>
            <option value="reaction_count">点赞最多</option>
            <option value="reply_count">回复最多</option>
            <option value="updated_at">最近更新</option>
          </select>
          <span class="sort-select-arrow pointer-events-none">
            <AppIcon name="expand_more" size-class="w-4 h-4" />
          </span>
        </div>
        <button
          class="p-2 rounded-lg hover:bg-white/10 text-discord-muted hover:text-white transition-colors flex-shrink-0"
          @click="store.toggleSortOrder()"
          :title="store.sortOrder === 'asc' ? '当前升序' : '当前降序'"
        >
          <AppIcon :name="store.sortOrder === 'asc' ? 'arrow_upward' : 'arrow_downward'" size-class="w-[18px] h-[18px]" />
        </button>

        <div class="w-px h-5 bg-white/10 flex-shrink-0" />

        <button
          class="p-2 rounded-lg transition-colors flex-shrink-0"
          :class="store.dataSaver ? 'bg-discord-primary/20 text-discord-primary' : 'text-discord-muted hover:text-white hover:bg-white/10'"
          :title="store.dataSaver ? '省流模式：已开启' : '省流模式：已关闭'"
          @click="store.toggleDataSaver()"
        >
          <AppIcon :name="store.dataSaver ? 'image_not_supported' : 'image'" size-class="w-[18px] h-[18px]" />
        </button>
      </div>
    </div>
  </header>
</template>

<script setup>
import AppIcon from './AppIcon.vue'
import { useAppStore } from '../stores/app'

const store = useAppStore()

let typingTimer = null
function onSearch() {
  if (store.view === 'booklists' || store.view === 'collections') {
    store.switchView('search')
    return
  }
  store.executeSearch()
}

function onInput() {
  clearTimeout(typingTimer)
  typingTimer = setTimeout(() => {
    if (store.view === 'follows') {
      store.applyFollowFilters()
    } else if (store.view === 'search') {
      store.executeSearch()
    }
  }, 600)
}
</script>
