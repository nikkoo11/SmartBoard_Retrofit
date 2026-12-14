<template>
  <div class="login-page">
    <header class="brand">
      <span class="mark" aria-hidden="true"><Monitor :size="26" /></span>
      <strong>Whiteboard Retrofit</strong>
    </header>
    <section class="login-card" aria-labelledby="login-title">
      <h1 id="login-title">Sign in</h1>
      <div v-if="accountCreated" class="login-notice" role="status">
        Account created. Please log in.
      </div>

      <form @submit.prevent="handleSubmit" class="login-form">
        <div class="field">
          <label for="username" class="field-label">Username or email</label>
          <div class="field-input-wrapper">
            <span class="field-icon" aria-hidden="true">
              <User :size="18" />
            </span>
            <input
              id="username"
              v-model="username"
              type="text"
              name="username"
              autocomplete="username"
              required
              class="field-input"
              :disabled="loading"
              placeholder="Enter your username or email"
            />
          </div>
        </div>

        <div class="field">
          <label for="password" class="field-label">Password</label>
          <div class="field-input-wrapper">
            <span class="field-icon" aria-hidden="true">
              <Lock :size="18" />
            </span>
            <input
              id="password"
              v-model="password"
              :type="showPassword ? 'text' : 'password'"
              name="password"
              autocomplete="current-password"
              required
              class="field-input field-input-with-toggle"
              :disabled="loading"
              placeholder="Enter your password"
            />
            <button
              type="button"
              class="field-toggle"
              @click="showPassword = !showPassword"
              :aria-label="showPassword ? 'Hide password' : 'Show password'"
            >
              <Eye v-if="showPassword" :size="18" />
              <EyeOff v-else :size="18" />
            </button>
          </div>
        </div>

        <p v-if="message" class="login-error" role="alert">{{ message }}</p>

        <button
          type="submit"
          class="btn-login"
          :disabled="loading"
        >
          <span v-if="loading" class="spinner btn-spinner" aria-hidden="true"></span>
          {{ loading ? 'Signing in…' : 'Sign in' }}
        </button>
      </form>
      <GoogleAccess :disabled="loading" />

      <div class="login-note">
        <p>Don't have an account? <router-link to="/register">Register</router-link></p>
      </div>
    </section>
  </div>
</template>

<script setup>
import { ref, computed } from 'vue'
import GoogleAccess from '../components/GoogleAccess.vue'
import { useRoute, useRouter } from 'vue-router'
import { Monitor, User, Lock, Eye, EyeOff } from 'lucide-vue-next'
import { useAuth } from '../composables/useAuth.js'

const route = useRoute()
const router = useRouter()
const { login, loading, user } = useAuth()

const username = ref('')
const password = ref('')
const showPassword = ref(false)
const message = ref('')

const accountCreated = computed(() => route.query.registered === '1')

function rolePath(role, teacherApprovalStatus) {
  if (role === 'admin') return '/admin'
  if (role === 'teacher') return '/teacher'
  if (role === 'student') return '/student'
  if (teacherApprovalStatus === 'pending') return '/pending-approval'
  if (teacherApprovalStatus === 'rejected') return '/application-rejected'
  return '/dashboard'
}

async function handleSubmit() {
  if (loading.value) return
  message.value = ''
  try {
    await login(username.value, password.value)
    password.value = ''
    await router.push(rolePath(user.value.role, user.value.teacher_approval_status))
  } catch (e) {
    message.value = e?.status === 401 ? 'Invalid username or password.'
      : e instanceof TypeError ? 'Unable to connect. Check your connection and try again.'
      : 'Unable to sign in. Please try again.'
  }
}
</script>

<style scoped>
.login-page {
  box-sizing: border-box; width: 100%; min-height: 100vh; min-height: 100dvh;
  display: flex; flex-direction: column; align-items: center; justify-content: center;
  gap: 24px; padding: 24px 16px; color: #11253f;
  background: radial-gradient(ellipse at top, #e5edf7, #f8fafc);
}
.brand { display: grid; justify-items: center; gap: 10px; font-size: 1.35rem; }
.mark { display: grid; place-items: center; width: 52px; height: 52px; background: #11253f; color: white; border-radius: 15px; }
.login-card { box-sizing: border-box; width: 100%; max-width: 416px; padding: clamp(22px, 5vw, 34px); background: white; border: 1px solid #e2e8f0; border-radius: 20px; box-shadow: 0 8px 28px #11253f0d; }
h1 { font-size: 1.5rem; margin: 0 0 22px; color: #11253f; text-align: left; }
.login-form { display: grid; gap: 18px; }
.field-label { display: block; margin-bottom: 6px; font-weight: 600; }
.field-input-wrapper { position: relative; }
.field-icon, .field-toggle { position: absolute; top: 0; height: 100%; display: grid; place-items: center; color: #305982; }
.field-icon { left: 14px; pointer-events: none; }
.field-input { box-sizing: border-box; width: 100%; height: 48px; padding: 0 12px 0 42px; color: #11253f; background: #fcfdfe; border: 1px solid #cbd5e1; border-radius: 9px; font-size: 1rem; }
.field-input-with-toggle { padding-right: 48px; }
.field-toggle {
  right: 0;
  width: 46px;
  /* Keep the icon-only control independent of the global legacy button rule. */
  padding: 0 !important;
  background: transparent !important;
  color: #64748b !important;
  border: 0;
  box-shadow: none;
}
.field-toggle:hover { color: #11253f !important; }
.login-page .field-toggle:focus-visible { outline: 2px solid #305982; outline-offset: -4px; }
.btn-login { width: 100%; min-height: 48px; border: 0; border-radius: 9px; color: white; background: #11253f; font-weight: 600; transition: background .15s; }
.btn-login:hover, .btn-login:active { background: #305982; }
.btn-login:disabled { opacity: .75; }
.login-page :focus-visible { outline: 3px solid #305982; outline-offset: 2px; }
.login-note { margin-top: 20px; text-align: center; font-size: .9rem; color: #64748b; }
.login-note p { margin: 0; }
.login-note a { color: #305982; text-decoration: underline; }
.login-error { color: #942929; margin: 0; }
.login-notice { margin-bottom: 12px; color: #176641; }
@media (prefers-reduced-motion: reduce) { .btn-login { transition: none; } }
</style>
