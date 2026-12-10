<script setup>
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { Monitor } from 'lucide-vue-next'
import RegisterForm from '../components/RegisterForm.vue'
import { api } from '../services/api.js'

const router = useRouter()

const loading = ref(false)
const error = ref(null)

async function handleSubmit(payload) {
  error.value = null
  loading.value = true
  try {
    await api.registerStudent(payload)
    router.push({ path: '/login', query: { registered: '1' } })
  } catch (err) {
    error.value = err && err.message ? err.message : 'Registration failed. Please try again.'
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="register-page">
    <div class="register-card">
      <!-- App brand -->
      <div class="login-brand">
        <div class="login-brand-icon" aria-hidden="true">
          <Monitor :size="20" />
        </div>
        <div class="login-brand-name">Whiteboard Retrofit</div>
      </div>

      <!-- Heading -->
      <h2 class="login-heading">Create Student Account</h2>

      <!-- Change role link -->
      <div class="change-role">
        <router-link to="/register">Change role</router-link>
      </div>

      <!-- Form -->
      <RegisterForm
        role="student"
        :loading="loading"
        :server-error="error"
        @submit="handleSubmit"
      />

      <!-- Navigation links -->
      <div class="login-note">
        <p>Already have an account? <router-link to="/login">Log in</router-link></p>
      </div>
    </div>
  </div>
</template>

<style scoped>
.register-page {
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
  --danger: #dc2626;
  --danger-text: #9b1c1c;
  --shadow-modal: 0 1px 3px rgba(23, 43, 77, 0.08), 0 1px 2px rgba(23, 43, 77, 0.04);
  --radius: .5rem;
  --radius-lg: .75rem;
}

.register-card {
  width: 100%;
  max-width: 420px;
  margin: 0 auto;
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  padding: 2rem 1.75rem;
  box-shadow: var(--shadow-modal);
}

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
  font-size: 1.25rem;
  font-weight: 650;
  color: var(--text);
  margin: 0 0 .25rem;
  text-align: center;
  letter-spacing: -.015em;
}

.change-role {
  text-align: center;
  margin-bottom: 1rem;
}

.change-role a {
  display: inline-flex;
  align-items: center;
  min-height: 36px;
  font-size: .8125rem;
  color: var(--muted);
  text-decoration: underline;
  text-underline-offset: 2px;
}

.change-role a:hover { color: var(--text); }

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
  .register-page {
    align-items: stretch;
    justify-content: flex-start;
  }
  .register-card {
    max-width: none;
    border: none;
    border-radius: 0;
    box-shadow: none;
    padding: 1.5rem 1rem;
  }
}
</style>
