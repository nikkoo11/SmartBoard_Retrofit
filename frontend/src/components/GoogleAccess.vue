<script setup>
import { onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { request } from '../services/api.js'
import { googleAvailable as available, checkGoogleAvailability } from '../composables/useGoogleAvailability.js'

const props = defineProps({ linking: Boolean, disabled: Boolean })
const route = useRoute()
const router = useRouter()
checkGoogleAvailability()
const busy = ref(false)
const password = ref('')
const message = ref('')
const controller = new AbortController()
onBeforeUnmount(() => controller.abort())

watch(() => route.query.google, outcome => {
  if (outcome === undefined) return
  if (outcome === 'not_completed') {
    message.value = 'Google sign-in was not completed. Please try again or sign in with your password.'
  }
  const query = { ...route.query }
  delete query.google
  router.replace({ path: route.path, query, hash: route.hash })
}, { immediate: true })

async function begin() {
  if (busy.value || props.disabled || !available.value || (props.linking && !password.value)) return
  busy.value = true
  message.value = ''
  const options = { method: 'POST', signal: controller.signal }
  if (props.linking) options.body = { password: password.value }
  password.value = ''
  try {
    const result = await request(props.linking ? '/auth/google/link/' : '/auth/google/start/', options)
    const url = new URL(result.authorization_url)
    if (url.origin !== 'https://accounts.google.com' || url.pathname !== '/o/oauth2/v2/auth'
        || url.username || url.password || url.hash) throw new Error('Invalid authorization URL')
    if (!controller.signal.aborted) window.location.assign(url.href)
  } catch {
    busy.value = false
    message.value = props.linking ? 'Unable to start linking. Check your password and try again.'
      : 'Unable to start Google sign-in. Try again or use your password.'
  }
}
</script>

<template>
  <template v-if="available">
    <p v-if="message" class="notice" role="alert">{{ message }}</p>
    <div v-if="!linking" class="divider">or</div>
    <form @submit.prevent="begin">
      <template v-if="linking">
        <h2>Link a Google account</h2>
        <label for="link-password">Current account password</label>
        <input id="link-password" type="password" autocomplete="current-password" v-model="password" required :disabled="busy">
      </template>
      <button class="google-button" type="submit" :disabled="busy || disabled">
        <svg aria-hidden="true" width="18" height="18" viewBox="0 0 48 48">
          <path fill="#4285F4" d="M43.6 24.5c0-1.4-.1-2.8-.4-4.1H24v7.8h11a9.5 9.5 0 0 1-4.1 6.2v5.1h6.6c3.9-3.6 6.1-8.9 6.1-15z"/>
          <path fill="#34A853" d="M24 44c5.5 0 10.1-1.8 13.5-4.9l-6.6-5.1c-1.8 1.2-4.1 1.9-6.9 1.9-5.3 0-9.8-3.6-11.4-8.4H5.8v5.3A20 20 0 0 0 24 44z"/>
          <path fill="#FBBC05" d="M12.6 27.5a12 12 0 0 1 0-7V15H5.8a20 20 0 0 0 0 18z"/>
          <path fill="#EA4335" d="M24 12.1c3 0 5.6 1 7.7 3l5.8-5.7A20 20 0 0 0 5.8 15l6.8 5.5C14.2 15.7 18.7 12.1 24 12.1z"/>
        </svg>
        {{ busy ? 'Opening Google…' : linking ? 'Link Google account' : 'Continue with Google' }}
      </button>
    </form>
  </template>
</template>

<style scoped>
.divider { display: flex; gap: .75rem; align-items: center; color: #64748b; font-size: .85rem; margin: 14px 0; }
.divider::before, .divider::after { content: ''; flex: 1; height: 1px; background: #dbe3ed; }
.google-button { display: flex; align-items: center; justify-content: center; gap: .65rem; width: 100%; min-height: 46px; background: white !important; color: #24364a !important; border: 1px solid #b9c5d1; border-radius: 9px; font-weight: 600; }
.google-button:hover { background: #f6f8fa !important; }
.google-button:disabled { opacity: .7; }
.google-button:focus-visible, input:focus-visible { outline: 3px solid #305982; outline-offset: 2px; }
.notice { color: #942929; margin: 12px 0; }
label { display: block; font-weight: 600; }
input { width: 100%; box-sizing: border-box; min-height: 46px; margin: .4rem 0 1rem; padding: .6rem; border: 1px solid #b9c5d1; border-radius: 8px; }
</style>
