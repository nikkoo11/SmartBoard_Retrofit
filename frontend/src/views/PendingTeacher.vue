<script setup>
import { useRouter } from 'vue-router'
import { useAuth } from '../composables/useAuth.js'

const router = useRouter()
const { isPendingTeacher, logout } = useAuth()

function goToLogin() {
  router.push('/login')
}

async function handleLogout() {
  await logout()
  router.push('/login')
}
</script>

<template>
  <div class="pending-page">
    <div class="pending-card">
      <div class="pending-brand text-center mb-6">
        <div class="pending-brand-icon">
          <svg viewBox="0 0 24 24"><rect x="3" y="3" width="18" height="14" rx="2"/><path d="M8 21h8M12 17v4"/></svg>
        </div>
        <div>
          <div class="pending-brand-name">Whiteboard Retrofit</div>
        </div>
      </div>

      <h2 class="pending-heading">Account Pending Approval</h2>
      <p class="pending-sub">
        Your teacher account has been created, but it is awaiting administrator approval.
      </p>
      <p class="pending-detail">
        You will not be able to access teacher features until an admin approves your account.
        Please check back later or contact your administrator.
      </p>

      <div class="pending-actions">
        <button class="btn btn-secondary" @click="goToLogin">Return to Login</button>
        <button class="btn btn-ghost" @click="handleLogout">Logout</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.pending-page {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 100vh;
  padding: 1.5rem;
  background: var(--bg);
}
.pending-card {
  width: 100%;
  max-width: 380px;
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  padding: 1.75rem 1.5rem;
  box-shadow: var(--shadow-modal);
}
.pending-brand {
  display: flex;
  align-items: center;
  gap: .75rem;
  justify-content: center;
}
.pending-brand-icon {
  width: 40px;
  height: 40px;
  background: var(--accent);
  border-radius: .75rem;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}
.pending-brand-icon svg {
  width: 20px;
  height: 20px;
  stroke: var(--on-accent);
  fill: none;
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
}
.pending-brand-name {
  font-size: 1.125rem;
  font-weight: 700;
  color: var(--sb-text-strong);
  letter-spacing: -.02em;
  line-height: 1.2;
}
.pending-brand-sub {
  font-size: .75rem;
  color: var(--sb-text);
  line-height: 1.3;
}
.pending-heading {
  font-size: 1.375rem;
  font-weight: 650;
  color: var(--text);
  margin: 0 0 .25rem;
  text-align: center;
  letter-spacing: -.015em;
}
.pending-sub {
  font-size: .875rem;
  color: var(--muted);
  margin: 0 0 1rem;
  text-align: center;
}
.pending-detail {
  font-size: .8125rem;
  color: var(--muted);
  margin: 0 0 1.5rem;
  text-align: center;
  line-height: 1.5;
}
.pending-actions {
  display: flex;
  flex-direction: column;
  gap: .5rem;
}
</style>
