<template>
  <div class="login-bg min-h-screen flex items-center justify-center font-sans text-discord-text p-4">
    <div class="relative z-10 w-full max-w-md">
      <div class="login-card bg-discord-sidebar rounded-2xl p-8 md:p-10 border border-white/10">
        <div class="flex flex-col items-center mb-8">
          <h1 class="text-2xl md:text-3xl font-bold text-white mb-2">{{ SITE_TITLE }}</h1>
          <p class="text-discord-muted text-sm text-center">元数据索引 · 多维搜索 · 只读浏览</p>
        </div>

        <form v-if="AUTH_MODE === 'api_token'" class="space-y-4" @submit.prevent="handleTokenLogin">
          <div>
            <label class="block text-xs text-discord-muted mb-2" for="api-token-input">访问令牌</label>
            <input
              id="api-token-input"
              v-model="tokenInput"
              type="password"
              autocomplete="current-password"
              placeholder="输入 API Token"
              class="w-full bg-discord-element text-white rounded-xl px-4 py-3 text-sm border border-white/10 focus:outline-none focus:ring-2 focus:ring-discord-primary"
            >
          </div>
          <p v-if="errorMsg" class="text-xs text-discord-red">{{ errorMsg }}</p>
          <button
            type="submit"
            :disabled="submitting"
            class="btn-discord w-full py-3.5 rounded-xl text-white font-bold text-sm transition-opacity disabled:opacity-60"
          >
            {{ submitting ? '验证中...' : '进入索引站' }}
          </button>
        </form>

        <div v-else-if="AUTH_MODE === 'cf_access'" class="space-y-4 text-center">
          <p class="text-discord-muted text-sm">此站点受 Cloudflare Access 会话保护，验证通过后自动进入。</p>
          <p v-if="errorMsg" class="text-xs text-discord-red">{{ errorMsg }}</p>
          <button
            class="btn-discord w-full py-3.5 rounded-xl text-white font-bold text-sm"
            @click="retryAccess"
          >
            重新校验会话
          </button>
        </div>

        <button
          v-else
          class="btn-discord w-full py-3.5 rounded-xl text-white font-bold text-sm flex items-center justify-center gap-2"
          @click="handleOAuthLogin"
        >
          使用账号登录
        </button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { useAuthStore } from '../stores/auth'
import { AUTH_MODE, SITE_TITLE } from '../config'

const router = useRouter()
const route = useRoute()
const auth = useAuthStore()

const tokenInput = ref('')
const errorMsg = ref('')
const submitting = ref(false)

function redirectBack() {
  const redirect = route.query.redirect || sessionStorage.getItem('login_redirect')
  sessionStorage.removeItem('login_redirect')
  if (redirect && !String(redirect).includes('/login')) {
    const target = String(redirect)
    if (target.startsWith('/')) {
      router.replace(target)
      return
    }
    if (target.startsWith(window.location.origin)) {
      router.replace({ name: 'main' })
      return
    }
  }
  router.replace({ name: 'main' })
}

async function handleTokenLogin() {
  if (!tokenInput.value.trim()) {
    errorMsg.value = '请输入访问令牌'
    return
  }
  errorMsg.value = ''
  submitting.value = true
  auth.applyToken(tokenInput.value.trim())
  const valid = await auth.verifyAuth()
  submitting.value = false
  if (valid) {
    redirectBack()
  } else {
    auth.applyToken('')
    errorMsg.value = '令牌无效或服务端不可达'
  }
}

async function retryAccess() {
  errorMsg.value = ''
  const valid = await auth.verifyAuth()
  if (valid) {
    redirectBack()
  } else {
    errorMsg.value = '尚未检测到有效 Access 会话，请刷新页面重新登录'
  }
}

function handleOAuthLogin() {
  const redirect = route.query.redirect
  if (redirect) sessionStorage.setItem('login_redirect', String(redirect))
  auth.login()
}

onMounted(async () => {
  auth.handleAuthHash()
  const valid = await auth.verifyAuth()
  if (valid) redirectBack()
})
</script>
