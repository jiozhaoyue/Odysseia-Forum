<template>
  <Teleport to="body">
    <Transition name="overlay">
      <div
        v-if="store.detailVisible"
        class="detail-overlay"
        @click="store.closeDetail()"
      >
        <Transition name="detail-card" appear>
          <div
            v-if="store.detailPost"
            class="detail-expanded-card"
            @click.stop
          >
            <!-- Close -->
            <button
              class="absolute top-3 right-3 z-20 bg-black/50 hover:bg-black/70 text-white rounded-full p-1.5 backdrop-blur-sm transition-colors"
              @click="store.closeDetail()"
              aria-label="关闭"
            >
              <AppIcon name="close" size-class="w-5 h-5" />
            </button>

            <!-- Image -->
            <div v-if="!store.dataSaver" class="detail-carousel-container w-full relative flex-shrink-0 border-b border-white/10">
              <ImageCarousel
                :images="store.detailPost.thumbnail_urls"
                :contain="true"
                :thread-id="String(store.detailPost.thread_id)"
                :channel-id="String(store.detailPost.channel_id || '')"
              />
            </div>

            <!-- Scrollable content -->
            <div class="flex-1 overflow-y-auto overflow-x-hidden p-4 md:p-5 custom-scrollbar">
              <!-- Tags -->
              <div class="flex flex-wrap gap-1.5 mb-3">
                <span
                  v-for="t in (store.detailPost.virtual_tags || [])"
                  :key="'v-' + t"
                  class="text-[10px] bg-indigo-500/15 text-indigo-300 px-2 py-1 rounded border border-indigo-500/40"
                >#{{ t }}</span>
                <span
                  v-for="t in (store.detailPost.tags || [])"
                  :key="'t-' + t"
                  class="text-[10px] bg-discord-sidebar text-discord-muted px-2 py-1 rounded border border-white/5"
                >#{{ t }}</span>
              </div>

              <!-- Title -->
              <h3 class="text-white font-bold text-lg mb-3 leading-snug">
                {{ store.detailPost.title }}
              </h3>

              <!-- Content -->
              <div class="md-content text-sm text-gray-300 mb-6" v-html="parsedContent" />

              <!-- Archive metadata (card, versions, review, pins) -->
              <section
                v-if="hasArchiveData"
                class="mt-4 pt-4 border-t border-white/10 space-y-3 text-xs"
              >
                <div v-if="archiveData.card" class="p-3 rounded-xl bg-discord-sidebar/80 border border-white/10 space-y-1">
                  <div class="flex flex-wrap items-center justify-between gap-2">
                    <span class="font-semibold text-white">角色卡：{{ archiveData.card.card_name || '未命名' }}</span>
                    <span class="px-2 py-0.5 rounded bg-emerald-500/20 text-emerald-300 text-[10px]">{{ archiveData.card.status }}</span>
                  </div>
                  <div v-if="archiveData.card.asset_rel_path" class="text-[11px] text-discord-muted font-mono break-all">
                    {{ archiveData.card.asset_rel_path }}
                  </div>
                  <div v-if="archiveData.card.notes" class="text-gray-300">{{ archiveData.card.notes }}</div>
                </div>

                <div v-if="archiveData.review" class="p-3 rounded-xl bg-discord-sidebar/80 border border-white/10 space-y-1">
                  <div class="flex flex-wrap items-center justify-between gap-2">
                    <span class="font-semibold text-white">评审记录 · {{ archiveData.review.lane || '默认' }}</span>
                    <span class="px-2 py-0.5 rounded bg-discord-primary/20 text-discord-primary text-[10px]">
                      {{ archiveData.review.verdict }} · {{ Number(archiveData.review.rank_score || 0).toFixed(1) }}
                    </span>
                  </div>
                  <div v-if="archiveData.review.reason" class="text-gray-300">{{ archiveData.review.reason }}</div>
                </div>

                <div v-if="archiveData.card_versions?.length" class="space-y-1.5">
                  <div class="font-semibold text-gray-200">版本记录 ({{ archiveData.card_versions.length }})</div>
                  <div
                    v-for="ver in archiveData.card_versions"
                    :key="ver.version_key"
                    class="flex flex-wrap items-center justify-between gap-2 px-3 py-1.5 rounded-lg bg-discord-sidebar/60 border border-white/5 text-[11px]"
                  >
                    <span class="text-gray-200 truncate">{{ ver.label || ver.filename || ver.version_key }}</span>
                    <span class="text-discord-muted">{{ ver.is_latest ? '最新' : ver.state }}</span>
                  </div>
                </div>

                <div v-if="archiveData.pins?.length" class="space-y-1.5">
                  <div class="font-semibold text-gray-200">置顶摘录 ({{ archiveData.pins.length }})</div>
                  <div
                    v-for="pin in archiveData.pins"
                    :key="pin.message_id"
                    class="p-2.5 rounded-lg bg-discord-sidebar/60 border border-white/5 text-[11px] text-gray-300 space-y-1"
                  >
                    <div class="text-discord-muted">{{ pin.author_name || '作者' }}</div>
                    <div class="whitespace-pre-wrap break-words">{{ pin.content }}</div>
                  </div>
                </div>
              </section>
            </div>

            <!-- Bottom actions -->
            <div class="p-4 border-t border-white/10 bg-discord-element/80 backdrop-blur-sm flex flex-col gap-3 flex-shrink-0">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <div class="flex items-center gap-2 min-w-0">
                  <img :src="authorAvatar" class="w-7 h-7 rounded-full ring-1 ring-white/10 flex-shrink-0" alt="">
                  <span
                    class="text-xs transition-colors truncate"
                    :class="authorUsername ? 'text-discord-primary cursor-pointer hover:text-white' : 'text-gray-400'"
                    @click="authorUsername && store.applyAuthorSearch(authorUsername)"
                  >{{ authorDisplayName }}</span>
                </div>
                <div class="flex flex-wrap items-center gap-2">
                  <button
                    class="px-2.5 py-1.5 rounded-lg text-xs font-medium border flex items-center gap-1 transition-colors"
                    :class="isCollected ? 'bg-yellow-500/20 border-yellow-500/40 text-yellow-300' : 'bg-discord-sidebar border-white/10 text-gray-200 hover:bg-white/10'"
                    @click="store.toggleCollectThread(store.detailPost)"
                  >
                    <AppIcon name="star" size-class="w-3.5 h-3.5" /> {{ isCollected ? '已收藏' : '收藏' }}
                  </button>
                  <button
                    class="px-2.5 py-1.5 rounded-lg text-xs font-medium border flex items-center gap-1 transition-colors"
                    :class="isFollowed ? 'bg-discord-primary/20 border-discord-primary/40 text-discord-primary' : 'bg-discord-sidebar border-white/10 text-gray-200 hover:bg-white/10'"
                    @click="store.toggleFollow(store.detailPost)"
                  >
                    <AppIcon name="bookmarks" size-class="w-3.5 h-3.5" /> {{ isFollowed ? '已关注' : '关注' }}
                  </button>
                  <button
                    class="px-2.5 py-1.5 rounded-lg text-xs font-medium border bg-discord-sidebar border-white/10 text-gray-200 hover:bg-white/10 flex items-center gap-1 transition-colors"
                    @click="store.openBooklistPicker(store.detailPost)"
                  >
                    <AppIcon name="menu_book" size-class="w-3.5 h-3.5" /> 加入书单
                  </button>
                  <a
                    :href="links.appLink"
                    class="bg-discord-primary hover:bg-discord-hover text-white px-3 py-1.5 rounded-lg text-xs font-bold flex items-center gap-1 shadow transition-all"
                  >
                    <AppIcon name="open_in_new" size-class="w-3.5 h-3.5" /> APP
                  </a>
                  <a
                    :href="links.webLink"
                    target="_blank"
                    rel="noopener noreferrer"
                    class="bg-discord-sidebar hover:bg-gray-700 text-white px-3 py-1.5 rounded-lg text-xs font-bold flex items-center gap-1 border border-white/10 transition-colors"
                  >
                    <AppIcon name="public" size-class="w-3.5 h-3.5" /> WEB
                  </a>
                </div>
              </div>
              <div v-if="store.view === 'follows'" class="flex justify-center">
                <button
                  @click="handleUnfollow"
                  class="bg-discord-red/20 hover:bg-discord-red text-discord-red hover:text-white px-4 py-1.5 rounded-lg text-xs font-bold border border-discord-red/30 transition-all flex items-center gap-1"
                >
                  <AppIcon name="remove_circle" size-class="w-3.5 h-3.5" /> 取消关注
                </button>
              </div>
            </div>
          </div>
        </Transition>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup>
import { ref, computed, watch } from 'vue'
import AppIcon from './AppIcon.vue'
import { useAppStore } from '../stores/app'
import { getThreadArchive } from '../api'
import { parseMarkdown, getAuthorAvatar, getAuthorDisplayName, getAuthorUsername, getPostLinks } from '../utils'
import ImageCarousel from './ImageCarousel.vue'

const store = useAppStore()
const archiveData = ref(null)

const hasArchiveData = computed(() => {
  const d = archiveData.value
  if (!d) return false
  return Boolean(d.card || d.review || (d.card_versions?.length) || (d.pins?.length))
})

watch(() => store.detailPost?.thread_id, async (tid) => {
  archiveData.value = null
  if (!tid) return
  const res = await getThreadArchive(tid)
  if (store.detailPost && String(store.detailPost.thread_id) === String(tid) && res) {
    archiveData.value = res
  }
}, { immediate: true })

const user = computed(() => store.detailPost?.author || {})
const authorAvatar = computed(() => getAuthorAvatar(user.value))
const authorDisplayName = computed(() => getAuthorDisplayName(user.value))
const authorUsername = computed(() => getAuthorUsername(user.value))
const parsedContent = computed(() => parseMarkdown(store.detailPost?.first_message_content || store.detailPost?.first_message_excerpt, true))
const links = computed(() => getPostLinks(store.detailPost || {}, store.view))
const isCollected = computed(() => store.detailPost && store.collectedThreadIds.has(String(store.detailPost.thread_id)))
const isFollowed = computed(() => store.detailPost && store.followedThreadIds.has(String(store.detailPost.thread_id)))

function handleUnfollow() {
  if (store.detailPost) {
    store.removeFollowAction(store.detailPost.thread_id)
    store.closeDetail()
  }
}
</script>
