<script setup>
import { ref, onMounted, watch, nextTick } from 'vue'
import { Bell, Clock, User, CheckCircle2, X } from 'lucide-vue-next'
import { api } from '../services/api.js'

const props = defineProps({
  open: { type: Boolean, default: false },
})

const emit = defineEmits(['close', 'mark-all-read'])
const closeButton = ref(null)
let opener

function closePanel() {
  emit('close')
  if (opener?.getClientRects().length && !opener.closest('[inert]')) {
    opener.focus({ preventScroll: true })
  } else {
    document.querySelector('.sb-mobile-toggle')?.focus({ preventScroll: true })
  }
}

const notifications = ref([])
const loading = ref(false)
const error = ref(null)
const empty = ref(false)
const page = ref(1)
const hasMore = ref(true)
const saving = new Set()
const savingAll = ref(false)

function formatDate(s) {
  if (!s) return '—'
  try {
    return new Date(s).toLocaleString(undefined, {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    })
  } catch {
    return s
  }
}

function isRead(n) {
  return Boolean(n.read)
}

function badgeClass(n) {
  return isRead(n) ? 'bg-muted text-text' : 'bg-accent text-on-accent'
}

async function fetchNotifications(reset = true) {
  if (loading.value) return
  loading.value = true
  error.value = null
  try {
    const params = reset ? '?page=1' : `?page=${page.value}`
    const data = await api.notifications(params)
    const results = data.results || data
    if (reset) {
      notifications.value = results
      page.value = 1
    } else {
      notifications.value = [...notifications.value, ...results]
    }
    hasMore.value = Boolean(data.next)
    empty.value = notifications.value.length === 0
  } catch (err) {
    error.value = err && err.message ? err.message : 'Failed to load notifications.'
    empty.value = false
  } finally {
    loading.value = false
  }
}

async function markRead(id) {
  if (saving.has(id)) return
  saving.add(id)
  const idx = notifications.value.findIndex((n) => n.id === id)
  try {
    await api.markNotificationRead(id)
    if (idx !== -1) {
      notifications.value[idx].read = true
    }
    emit('mark-all-read')
  } catch (err) {
    // Do not mark locally on failure; leave state as-is
    console.error('Failed to mark notification as read', err)
  } finally {
    saving.delete(id)
  }
}

async function markAllRead() {
  if (savingAll.value) return
  savingAll.value = true
  try {
    const data = await api.markAllNotificationsRead()
    notifications.value = notifications.value.map((n) => ({ ...n, read: true }))
    emit('mark-all-read', data.updated_count || 0)
  } catch (err) {
    error.value = err && err.message ? err.message : 'Failed to mark all as read.'
  } finally {
    savingAll.value = false
  }
}

async function loadMore() {
  if (loading.value || !hasMore.value) return
  await fetchNotifications(false)
}

onMounted(() => {
  fetchNotifications()
})

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) {
      opener = document.activeElement
      nextTick(() => closeButton.value?.focus({ preventScroll: true }))
      fetchNotifications()
    }
  }
)
</script>

<template>
  <div v-if="open" class="notification-panel" role="region" aria-label="Notifications"
       @keydown.esc.stop="closePanel">
    <div class="notification-header">
      <h2 style="font-size:.9375rem; font-weight:600; color:var(--text); margin:0;">Notifications</h2>
      <button
        v-if="notifications.length > 0 && notifications.some((n) => !n.read)"
        class="btn btn-secondary btn-sm"
        @click="markAllRead"
        :disabled="savingAll"
      >
        <span v-if="savingAll" style="font-size:.75rem;">Marking…</span>
        <span v-else>Mark all as read</span>
      </button>
      <button ref="closeButton" type="button" class="btn btn-ghost btn-sm"
              aria-label="Close notifications" @click="closePanel">
        <X :size="18" aria-hidden="true" />
      </button>
    </div>

    <div v-if="loading" class="notification-loading" style="padding:1rem; text-align:center; color:var(--muted);">
      <span class="spinner" style="width:14px;height:14px;border-width:2px;"></span>
      <span style="margin-left:.5rem;">Loading…</span>
    </div>

    <div v-if="error && !loading" class="alert alert-error" style="padding:.75rem 1rem; margin-bottom:.5rem;">
      {{ error }}
    </div>

    <div v-if="empty && !loading" class="notification-empty" style="padding:1.5rem 1rem; text-align:center; color:var(--muted);">
      <Bell style="width:32px;height:32px;opacity:.4; margin-bottom:.5rem;" />
      <p style="margin:0; font-size:.875rem;">No notifications yet.</p>
    </div>

    <ul v-if="notifications.length > 0" style="margin:0; padding:0; list-style:none; max-height:400px; overflow-y:auto;">
      <li
        v-for="n in notifications"
        :key="n.id"
        style="display:flex; flex-direction:column; gap:.25rem; padding:.75rem 1rem; border-bottom:1px solid var(--border); cursor:pointer;"
        @click="!isRead(n) ? markRead(n.id) : null"
        :class="{ 'bg-panel2': !isRead(n) }"
      >
        <div style="display:flex; align-items:flex-start; justify-content:space-between; gap:.5rem;">
          <div style="min-width:0; flex:1;">
            <div style="font-size:.875rem; color:var(--text); font-weight:500; overflow-wrap:anywhere;">
              {{ n.description }}
            </div>
            <div style="display:flex; align-items:center; gap:.5rem; font-size:.75rem; color:var(--muted); margin-top:.125rem;">
              <span v-if="n.actor_username">{{ n.actor_username }}</span>
              <span v-if="n.verb">• {{ n.verb }}</span>
              <span>{{ formatDate(n.created_at) }}</span>
            </div>
          </div>
          <span
            v-if="!isRead(n)"
            class="badge"
            :class="badgeClass(n)"
            style="font-size:.6875rem; padding:.125rem .5rem; flex-shrink:0;"
          >
            New
          </span>
        </div>
        <button
          v-if="!isRead(n)"
          class="btn btn-ghost btn-sm"
          @click.stop="markRead(n.id)"
          style="margin-top:.25rem; padding:.2rem .5rem; font-size:.75rem; color:var(--accent);"
          :disabled="saving.has(n.id)"
        >
          <CheckCircle2 style="width:12px;height:12px;" />
          <span>Mark as read</span>
        </button>
      </li>
    </ul>

    <div v-if="hasMore && !loading" style="padding:.5rem 1rem; text-align:center;">
      <button class="btn btn-secondary btn-sm" @click="loadMore">
        <span style="font-size:.75rem;">Load more</span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.notification-panel {
  position: fixed;
  top: 1rem;
  right: 1rem;
  z-index: 50;
  width: min(420px, 100% - 2rem);
  max-height: min(560px, 100dvh - 2rem);
  overflow: auto;
  overscroll-behavior: contain;
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: .75rem;
  box-shadow: 0 8px 32px rgb(0 0 0 / 16%);
  display: flex;
  flex-direction: column;
}
.notification-header {
  display: flex;
  flex-wrap: wrap;
  gap: .5rem;
  align-items: center;
  justify-content: space-between;
  padding: .75rem 1rem;
  border-bottom: 1px solid var(--border);
}
.notification-loading,
.notification-empty {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
}
</style>
