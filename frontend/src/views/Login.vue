<template>
  <div class="login-page">
    <!-- Login form panel -->
    <div class="login-card">
      <!-- App brand -->
      <div class="login-brand">
        <div class="login-brand-icon" aria-hidden="true">
          <Monitor :size="20" />
        </div>
        <div class="login-brand-name">Whiteboard Retrofit</div>
      </div>

      <!-- Heading -->
      <h2 class="login-heading">Log in to your Whiteboard Retrofit account</h2>

      <!-- Account created notice (shown after student registration) -->
      <div v-if="accountCreated" class="login-notice" role="status">
        Account created. Please log in.
      </div>

      <!-- Student / Teacher toggle -->
      <div class="role-toggle">
        <button
          type="button"
          class="role-btn"
          :class="{ 'role-btn-active': loginRole === 'student' }"
          @click="loginRole = 'student'"
          :aria-pressed="loginRole === 'student'"
          aria-label="Student"
        >
          Student
        </button>
        <button
          type="button"
          class="role-btn"
          :class="{ 'role-btn-active': loginRole === 'teacher' }"
          @click="loginRole = 'teacher'"
          :aria-pressed="loginRole === 'teacher'"
          aria-label="Teacher"
        >
          Teacher
        </button>
      </div>

      <form @submit.prevent="handleSubmit" class="login-form" novalidate>
        <div class="field">
          <label for="email" class="field-label">Email address</label>
          <div class="field-input-wrapper">
            <span class="field-icon" aria-hidden="true">
              <Mail :size="18" />
            </span>
            <input
              id="email"
              v-model="email"
              type="email"
              name="username"
              autocomplete="email"
              required
              class="field-input"
              :disabled="loading"
              placeholder="Enter your email address"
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

        <p v-if="error" class="login-error" role="alert">{{ error }}</p>

        <button
          type="submit"
          class="btn-login"
          :disabled="loading || !email || !password"
        >
          <span v-if="loading" class="spinner btn-spinner" aria-hidden="true"></span>
          {{ loading ? 'Signing in…' : 'Log in' }}
        </button>
      </form>

      <div class="login-note">
        <p>Don't have an account? <router-link to="/register">Register</router-link></p>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Monitor, Mail, Lock, Eye, EyeOff } from 'lucide-vue-next'
import { useAuth } from '../composables/useAuth.js'

const route = useRoute()
const router = useRouter()
const { login, loading, error, user } = useAuth()

const email = ref('')
const password = ref('')
const showPassword = ref(false)
const loginRole = ref('student')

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
  error.value = null
  try {
    await login(email.value, password.value)
    password.value = ''
    await router.push(rolePath(user.value.role, user.value.teacher_approval_status))
  } catch (e) {
    // error already surfaced by useAuth
  }
}
</script>

<style scoped>
.login-page {
  min-height: 100vh;
  width: 100%;
  margin: 0;
  padding: 24px;
  display: flex;
  align-items: center;
  justify-content: center;
  background: #f5f7fb;
  color: #172b4d;
  overflow-y: auto;
  --bg: #f8fafc;
  --panel: #ffffff;
  --panel2: #f8fafc;
  --input-bg: #ffffff;
  --border: #e2e8f0;
  --border-strong: #cbd5e1;
  --accent: #1e3a8a;
  --accent-h: #1e40af;
  --on-accent: #ffffff;
  --text: #172b4d;
  --muted: #64748b;
  --success: #15803d;
  --danger: #dc2626;
  --success-text: #136c43;
  --danger-text: #9b1c1c;
  --shadow-modal: 0 1px 3px rgba(23, 43, 77, 0.08), 0 1px 2px rgba(23, 43, 77, 0.04);
  --radius: .5rem;
  --radius-lg: .75rem;
}

.login-card {
  width: 100%;
  max-width: 400px;
  margin: 0 auto;
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  padding: 2rem 1.75rem;
  box-shadow: var(--shadow-modal);
}

/* Brand */
.login-brand {
  display: flex;
  align-items: center;
  gap: .75rem;
  justify-content: center;
  margin-bottom: 1rem;
}

.login-brand-icon {
  width: 40px;
  height: 40px;
  background: var(--accent);
  color: var(--on-accent);
  border-radius: .75rem;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.login-brand-name {
  font-size: 1.125rem;
  font-weight: 700;
  color: var(--text);
  letter-spacing: -.02em;
  line-height: 1.2;
}

.login-heading {
  font-size: 1.0625rem;
  font-weight: 600;
  color: var(--text);
  margin: 0 0 1rem;
  text-align: center;
  letter-spacing: -.015em;
}

/* Account created notice */
.login-notice {
  margin: 0 0 1rem;
  padding: .625rem .875rem;
  background: color-mix(in srgb, var(--success) 10%, transparent);
  border: 1px solid color-mix(in srgb, var(--success) 35%, transparent);
  border-left-width: 4px;
  border-radius: var(--radius);
  font-size: .8125rem;
  color: var(--success-text);
  text-align: center;
}

/* Role toggle: light track, white selected pill */
.login-card .role-toggle {
  display: flex;
  background: #eef2f9;
  border: none;
  border-radius: 12px;
  padding: 4px;
  margin: 0 0 1.25rem;
  max-width: none;
  width: 100%;
}

.login-card .role-toggle .role-btn {
  flex: 1;
  min-height: 40px;
  padding: .5rem 1rem;
  font-size: .875rem;
  font-weight: 600;
  background: transparent !important;
  color: #334155 !important;
  border: none;
  border-radius: 9px;
  box-shadow: none;
  cursor: pointer;
  transition: background .15s, color .15s;
  text-align: center;
}

.login-card .role-toggle .role-btn:focus-visible {
  outline: 2px solid #1e3a8a;
  outline-offset: 2px;
}

.login-card .role-toggle .role-btn.role-btn-active {
  background: #ffffff !important;
  color: #0f2a5c !important;
  box-shadow: 0 1px 3px rgba(15, 42, 92, 0.2);
}

/* Form */
.login-form {
  display: flex;
  flex-direction: column;
  gap: 1rem;
}

.field {
  display: flex;
  flex-direction: column;
  gap: .375rem;
}

.field-label {
  font-size: .8125rem;
  font-weight: 600;
  color: var(--muted);
}

.field-input-wrapper {
  position: relative;
  display: flex;
  align-items: center;
}

.field-icon {
  position: absolute;
  left: .75rem;
  display: flex;
  align-items: center;
  color: var(--muted);
  pointer-events: none;
}

.field-input {
  width: 100%;
  padding-left: 2.5rem;
  min-height: 44px;
}

.field-input-with-toggle {
  padding-right: 2.75rem;
}

/* Eye button: transparent icon inside the field */
.login-card .field-toggle {
  position: absolute;
  right: 0;
  width: 44px;
  height: 44px;
  padding: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  background: transparent !important;
  color: #475569 !important;
  border: none;
  box-shadow: none;
  cursor: pointer;
}
.login-card .field-toggle:hover { color: #0f2a5c !important; }

.login-error {
  font-size: .8125rem;
  color: var(--danger-text);
  margin: 0;
  text-align: center;
}

.btn-login {
  width: 100%;
  min-height: 44px;
  padding: .65rem 1rem;
  border-radius: var(--radius);
  border: none;
  background: var(--accent);
  color: var(--on-accent);
  font-weight: 600;
  font-size: .9375rem;
  cursor: pointer;
  transition: background .15s, opacity .15s;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: .5rem;
}
.btn-login:hover:not(:disabled) { background: var(--accent-h); }
.btn-login:disabled { opacity: .5; cursor: not-allowed; }

.btn-spinner {
  width: 16px;
  height: 16px;
  border-width: 2px;
  border-color: rgba(255, 255, 255, 0.35);
  border-top-color: #ffffff;
}

.login-note {
  margin-top: 1.25rem;
  padding-top: 1rem;
  border-top: 1px solid var(--border);
  text-align: center;
  font-size: .8125rem;
  color: var(--muted);
}
.login-note p { margin: 0; }
.login-note a {
  color: var(--accent);
  text-decoration: underline;
  text-underline-offset: 2px;
  font-weight: 500;
}
.login-note a:hover { color: var(--accent-h); }

@media (max-width: 768px) {
  .login-page {
    align-items: stretch;
    justify-content: flex-start;
  }
  .login-card {
    max-width: none;
    border: none;
    border-radius: 0;
    box-shadow: none;
    padding: 1.5rem 1rem;
  }
  .login-card .role-toggle .role-btn {
    min-height: 44px;
  }
}
</style>
