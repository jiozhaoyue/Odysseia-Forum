import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { checkAuth as apiCheckAuth, setToken, getToken, setUnauthorizedHandler } from '../api'
import { AUTH_MODE, OAUTH_LOGIN_URL, OAUTH_LOGOUT_URL } from '../config'

export const useAuthStore = defineStore('auth', () => {
  const user = ref(null)
  const token = ref(getToken())
  const verified = ref(false)

  const isLoggedIn = computed(() => verified.value || !!token.value)
  const isAdmin = computed(() => Array.isArray(user.value?.roles) && user.value.roles.includes('admin'))
  const avatarUrl = computed(() => {
    if (!user.value) return ''
    if (user.value.avatar_url) return user.value.avatar_url
    return ''
  })

  function handleAuthHash() {
    const stored = getToken()
    if (stored && stored !== token.value) {
      token.value = stored
      return true
    }
    return false
  }

  function applyToken(newToken) {
    setToken(newToken)
    token.value = newToken || ''
  }

  async function verifyAuth() {
    const d = await apiCheckAuth()
    if (d && d.loggedIn) {
      user.value = d.user
      verified.value = true
      return true
    }
    verified.value = false
    return false
  }

  function login() {
    if (AUTH_MODE === 'discord_oauth_cached') {
      window.location.href = OAUTH_LOGIN_URL
    }
  }

  function logout(redirect = true) {
    setToken('')
    token.value = ''
    user.value = null
    verified.value = false
    if (redirect && AUTH_MODE === 'discord_oauth_cached') {
      window.location.href = OAUTH_LOGOUT_URL
    }
  }

  function setupUnauthorizedHandler(router) {
    setUnauthorizedHandler(() => {
      logout(false)
      router.push({ name: 'login', query: { redirect: window.location.href } })
    })
  }

  return {
    user, token, verified, isLoggedIn, isAdmin, avatarUrl,
    handleAuthHash, applyToken, verifyAuth, login, logout, setupUnauthorizedHandler,
  }
})
