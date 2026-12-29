<template>
  <!-- Backdrop -->
  <Transition name="backdrop">
    <div
      v-if="store.sidebarOpen"
      class="fixed inset-0 bg-black/70 z-30 md:hidden"
      @click="store.toggleSidebar(false)"
    />
  </Transition>

  <!-- Sidebar -->
  <aside
    class="fixed inset-y-0 left-0 z-40 w-72 bg-discord-sidebar flex flex-col border-r border-white/5 shadow-2xl md:shadow-none md:static md:w-64 md:flex-shrink-0 transition-transform duration-300 ease-[cubic-bezier(0.4,0,0.2,1)]"
    :class="store.sidebarOpen ? 'translate-x-0' : '-translate-x-full md:translate-x-0'"
  >
    <!-- Header -->
    <div class="p-4 font-bold text-lg text-white border-b border-white/5 flex items-center justify-between">
      <div class="flex items-center gap-2.5 min-w-0">
        <span class="tracking-tight truncate">{{ store.siteTitle }}</span>
      </div>
      <button class="md:hidden text-discord-muted hover:text-white transition-colors" @click="store.toggleSidebar(false)">
        <AppIcon name="close" size-class="w-5 h-5" />
      </button>
    </div>

    <!-- Navigation -->
    <nav class="flex-1 overflow-y-auto p-2 space-y-1 custom-scrollbar">
      <button
        class="nav-btn"
        :class="store.view === 'search' ? 'nav-btn-active' : 'nav-btn-inactive'"
        @click="store.switchView('search')"
      >
        <AppIcon name="search" size-class="w-[18px] h-[18px]" />
        <span>搜索发现</span>
      </button>

      <button
        class="nav-btn relative"
        :class="store.view === 'follows' ? 'nav-btn-active' : 'nav-btn-inactive'"
        @click="store.switchView('follows')"
      >
        <AppIcon name="bookmarks" size-class="w-[18px] h-[18px]" />
        <span>关注列表</span>
        <Transition name="badge">
          <span
            v-if="store.unreadCount > 0"
            class="absolute right-2 bg-discord-red text-white text-[10px] font-bold px-1.5 py-0.5 rounded-full min-w-[18px] text-center"
          >
            {{ Math.min(store.unreadCount, 99) }}
          </span>
        </Transition>
      </button>

      <button
        class="nav-btn"
        :class="store.view === 'collections' ? 'nav-btn-active' : 'nav-btn-inactive'"
        @click="store.switchView('collections')"
      >
        <AppIcon name="star" size-class="w-[18px] h-[18px]" />
        <span>我的收藏</span>
      </button>

      <button
        class="nav-btn"
        :class="store.view === 'booklists' ? 'nav-btn-active' : 'nav-btn-inactive'"
        @click="store.switchView('booklists')"
      >
        <AppIcon name="menu_book" size-class="w-[18px] h-[18px]" />
        <span>书单管理</span>
      </button>

      <!-- Tools -->
      <div class="pt-2 space-y-1 border-t border-white/5 mt-2">
        <button class="nav-btn nav-btn-inactive" @click="store.prefsModalVisible = true; store.toggleSidebar(false)">
          <AppIcon name="settings" size-class="w-[18px] h-[18px]" />
          <span>偏好设置</span>
        </button>
        <button v-if="auth.isAdmin" class="nav-btn nav-btn-inactive" @click="store.syncModalVisible = true; store.toggleSidebar(false)">
          <AppIcon name="tune" size-class="w-[18px] h-[18px]" />
          <span>同步与系统</span>
        </button>
        <button class="nav-btn nav-btn-inactive" @click="store.dataModalVisible = true; store.toggleSidebar(false)">
          <AppIcon name="sync" size-class="w-[18px] h-[18px]" />
          <span>数据导入/导出</span>
        </button>
      </div>

      <!-- All Channels -->
      <div class="pt-3 pb-1 border-t border-white/5 mt-2">
        <button
          class="nav-btn"
          :class="store.view === 'search' && !store.channelId ? 'nav-btn-active' : 'nav-btn-inactive'"
          @click="store.view = 'search'; store.selectChannel('global')"
        >
          <AppIcon name="apps" size-class="w-[18px] h-[18px]" />
          <span>全部频道</span>
        </button>
      </div>

      <!-- Dynamic guild -> category -> channel tree from /v1/meta/guilds & /v1/meta/channels -->
      <div v-if="store.channelTree.length" class="space-y-3 pt-2">
        <div v-for="g in store.channelTree" :key="g.guild_id" class="space-y-1.5">
          <div class="px-2.5 flex items-center gap-2 text-xs font-bold text-gray-200">
            <img
              v-if="g.icon_url"
              :src="g.icon_url"
              alt=""
              class="w-5 h-5 rounded-full object-cover flex-shrink-0 ring-1 ring-white/10"
            >
            <span v-else class="w-5 h-5 rounded-full bg-discord-element text-[10px] flex items-center justify-center text-discord-muted flex-shrink-0">
              {{ (g.name || 'S').slice(0, 1) }}
            </span>
            <span class="truncate">{{ g.name }}</span>
          </div>
          <div v-for="cat in g.categories" :key="g.guild_id + ':' + cat.name" class="space-y-0.5">
            <div class="px-3 pt-1 text-[10px] font-bold text-discord-muted uppercase tracking-wider truncate">
              {{ cat.name }}
            </div>
            <button
              v-for="ch in cat.channels"
              :key="ch.id"
              class="nav-btn"
              :class="store.view === 'search' && store.channelId === ch.id ? 'nav-btn-active' : 'nav-btn-inactive'"
              @click="store.view = 'search'; store.selectChannel(ch.id)"
            >
              <AppIcon name="tag" size-class="w-[15px] h-[15px]" />
              <span class="truncate flex-1 text-left">{{ ch.name }}</span>
              <span v-if="ch.thread_count > 0" class="text-[10px] text-discord-muted flex-shrink-0">{{ ch.thread_count }}</span>
            </button>
          </div>
        </div>
      </div>
    </nav>

    <!-- User Area -->
    <div class="p-3 bg-discord-element/50 border-t border-white/5">
      <div v-if="auth.user" class="flex items-center gap-2.5">
        <div class="flex-1 min-w-0">
          <div class="text-xs font-bold text-white truncate">{{ auth.user.global_name || auth.user.name || auth.user.id }}</div>
          <div class="text-[10px] text-discord-muted truncate">{{ auth.user.provider === 'cf_access' ? 'Cloudflare Access' : auth.user.provider }}{{ auth.isAdmin ? ' · 管理员' : '' }}</div>
        </div>
        <button
          v-if="auth.user.provider !== 'cf_access'"
          @click="auth.logout()"
          class="text-discord-muted hover:text-discord-red transition-colors p-1 rounded hover:bg-white/5"
          title="退出登录"
        >
          <AppIcon name="logout" size-class="w-5 h-5" />
        </button>
      </div>
      <button v-else @click="auth.login()" class="w-full bg-discord-primary hover:bg-discord-hover text-white py-2.5 rounded-lg text-sm font-medium transition-colors">
        登录
      </button>
    </div>
  </aside>
</template>

<script setup>
import AppIcon from './AppIcon.vue'
import { useAppStore } from '../stores/app'
import { useAuthStore } from '../stores/auth'

const store = useAppStore()
const auth = useAuthStore()
</script>
