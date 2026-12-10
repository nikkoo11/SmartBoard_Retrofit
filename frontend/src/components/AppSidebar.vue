<script setup>
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import {
  Monitor,
  PanelLeftClose,
  PanelLeftOpen,
  Menu,
  X,
  LogOut,
} from 'lucide-vue-next'
import { useAuth } from '../composables/useAuth.js'
import { getSidebarMenu } from '../config/sidebarMenu.js'

const props = defineProps({
  unreadCount: {
    type: Number,
    default: 0,
  },
  authError: {
    type: String,
    default: '',
  },
})

const emit = defineEmits(['toggle-notifications', 'logout'])

const route = useRoute()
const { user, role, isAuthenticated, loading } = useAuth()

const mobileOpen = ref(false)
const COLLAPSE_KEY = 'smartboard_sidebar_collapsed'
const collapsed = ref(false)

try {
  collapsed.value = localStorage.getItem(COLLAPSE_KEY) === '1'
} catch {}

function toggleCollapse() {
  collapsed.value = !collapsed.value
  try {
    localStorage.setItem(COLLAPSE_KEY, collapsed.value ? '1' : '0')
  } catch {}
}

function focusSection() {
  document.getElementById('my-section')?.focus()
}

function closeMobile() {
  mobileOpen.value = false
}

watch(
  () => route.fullPath,
  () => {
    mobileOpen.value = false
  }
)

const menuItems = computed(() => getSidebarMenu(role.value))

const roleLabel = computed(() => {
  if (role.value === 'admin') return 'Administrator'
  if (role.value === 'teacher') return 'Professor'
  if (role.value === 'student') return 'Student'
  return ''
})

const displayName = computed(() => {
  if (!user.value) return ''
  return user.value.display_name || user.value.username || 'User'
})

const userInitial = computed(() => {
  return (displayName.value || '?').charAt(0).toUpperCase()
})

function isActive(item) {
  if (!item.to) return false
  if (item.to.includes('#') || (route.path === '/student' && route.hash)) return route.fullPath === item.to
  if (route.path === item.to) return true
  if (item.to === '/sessions' && route.path.startsWith('/sessions/')) return true
  return false
}

function handleAction(item) {
  if (item.action === 'notifications') {
    emit('toggle-notifications')
    closeMobile()
  }
}

function onLogout() {
  closeMobile()
  emit('logout')
}
</script>

<template>
  <!-- Mobile backdrop -->
  <div
    v-if="mobileOpen"
    class="sb-backdrop"
    @click="closeMobile"
    aria-hidden="true"
  />

  <!-- Mobile drawer toggle -->
  <button
    type="button"
    class="sb-mobile-toggle"
    @click="mobileOpen = !mobileOpen"
    :aria-expanded="mobileOpen"
    aria-label="Toggle navigation"
  >
    <X v-if="mobileOpen" :size="18" aria-hidden="true" />
    <Menu v-else :size="18" aria-hidden="true" />
    <span>{{ mobileOpen ? 'Close' : 'Menu' }}</span>
  </button>

  <!-- Sidebar -->
  <aside
    class="sb-sidebar"
    :class="{ 'sb-sidebar--collapsed': collapsed, 'sb-sidebar--open': mobileOpen }"
    aria-label="Primary navigation"
  >
    <!-- Brand + Desktop Collapse Toggle -->
    <div class="sb-header">
      <div class="sb-brand">
        <div class="sb-brand-icon" aria-hidden="true">
          <Monitor :size="20" />
        </div>
        <div v-show="!collapsed" class="sb-brand-text">
          <div class="sb-brand-name">SmartBoard</div>
          <div class="sb-brand-sub">Retrofit System</div>
        </div>
      </div>

      <button
        type="button"
        class="sb-collapse-btn"
        @click="toggleCollapse"
        :aria-label="collapsed ? 'Expand sidebar' : 'Collapse sidebar'"
        :title="collapsed ? 'Expand sidebar' : 'Collapse sidebar'"
      >
        <PanelLeftOpen v-if="collapsed" :size="18" aria-hidden="true" />
        <PanelLeftClose v-else :size="18" aria-hidden="true" />
      </button>
    </div>

    <!-- Role-based navigation items -->
    <nav class="sb-nav">
      <template v-for="item in menuItems" :key="item.key">
        <!-- Existing route link -->
        <router-link
          v-if="item.to"
          :to="item.to"
          class="sb-item"
          :class="{ 'sb-item--active': isActive(item) }"
          :title="collapsed ? item.label : undefined"
          @click="closeMobile(); if (item.to === route.fullPath && route.hash === '#my-section') focusSection()"
        >
          <component :is="item.icon" :size="18" class="sb-item-icon" aria-hidden="true" />
          <span v-show="!collapsed" class="sb-item-label">{{ item.label }}</span>
        </router-link>

        <!-- Action item (e.g. Notifications panel) -->
        <button
          v-else-if="item.action"
          type="button"
          class="sb-item sb-item--btn"
          :title="collapsed ? item.label : undefined"
          :aria-label="item.action === 'notifications' ? `Notifications (${unreadCount} unread)` : item.label"
          @click="handleAction(item)"
        >
          <span class="sb-icon-wrap">
            <component :is="item.icon" :size="18" class="sb-item-icon" aria-hidden="true" />
            <span v-if="collapsed && item.action === 'notifications' && unreadCount > 0" class="sb-dot" />
          </span>
          <span v-show="!collapsed" class="sb-item-label">{{ item.label }}</span>
          <span
            v-if="!collapsed && item.action === 'notifications' && unreadCount > 0"
            class="sb-badge"
          >
            {{ unreadCount }}
          </span>
        </button>

        <!-- Missing route item (disabled, no invented route) -->
        <button
          v-else
          type="button"
          class="sb-item sb-item--disabled"
          disabled
          aria-disabled="true"
          :title="`${item.label} (route not yet available)`"
        >
          <component :is="item.icon" :size="18" class="sb-item-icon" aria-hidden="true" />
          <span v-show="!collapsed" class="sb-item-label">{{ item.label }}</span>
        </button>
      </template>
    </nav>

    <!-- Footer: User Profile & Separated Logout -->
    <div v-if="isAuthenticated" class="sb-footer">
      <div class="sb-user" :title="collapsed ? `${displayName} (${roleLabel})` : undefined">
        <span class="sb-avatar" aria-hidden="true">{{ userInitial }}</span>
        <div v-show="!collapsed" class="sb-user-meta">
          <div class="sb-user-name">{{ displayName }}</div>
          <div v-if="roleLabel" class="sb-user-role">{{ roleLabel }}</div>
        </div>
      </div>

      <div class="sb-logout-wrap">
        <button
          type="button"
          class="sb-item sb-item--logout"
          :disabled="loading"
          :title="collapsed ? 'Logout' : undefined"
          @click="onLogout"
        >
          <LogOut :size="18" class="sb-item-icon" aria-hidden="true" />
          <span v-show="!collapsed" class="sb-item-label">{{ loading ? 'Signing out…' : 'Logout' }}</span>
        </button>
        <p v-if="authError && !collapsed" class="sb-error" role="alert">{{ authError }}</p>
      </div>
    </div>
  </aside>
</template>

<style scoped>
.sb-sidebar {
  width: 260px;
  flex-shrink: 0;
  background: #ffffff;
  border-right: 1px solid #e2e8f0;
  padding: 1rem .75rem;
  display: flex;
  flex-direction: column;
  gap: .75rem;
  position: sticky;
  top: 0;
  height: 100vh;
  height: 100dvh;
  overflow-y: auto;
  overflow-x: hidden;
  transition: width .2s ease, transform .25s ease;
  z-index: 30;
}

.sb-sidebar--collapsed {
  width: 72px;
  padding: 1rem .5rem;
}

/* Header / Brand */
.sb-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: .5rem;
  padding: .25rem .25rem .875rem;
  border-bottom: 1px solid #e2e8f0;
}

.sb-sidebar--collapsed .sb-header {
  flex-direction: column;
  gap: .625rem;
  padding-bottom: .75rem;
}

.sb-brand {
  display: flex;
  align-items: center;
  gap: .625rem;
  min-width: 0;
}

.sb-brand-icon {
  width: 36px;
  height: 36px;
  border-radius: .5rem;
  background: #1e3a8a;
  color: #ffffff;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.sb-brand-text {
  min-width: 0;
}

.sb-brand-name {
  font-size: 1rem;
  font-weight: 700;
  color: #1e3a8a;
  letter-spacing: -.02em;
  line-height: 1.2;
  white-space: nowrap;
}

.sb-brand-sub {
  font-size: .7rem;
  color: #64748b;
  line-height: 1.2;
  white-space: nowrap;
}

.sb-collapse-btn {
  width: 32px;
  height: 32px;
  padding: 0;
  border-radius: .375rem;
  border: 1px solid #e2e8f0;
  background: #ffffff;
  color: #1e3a8a;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  cursor: pointer;
  transition: background .15s, border-color .15s;
}

.sb-collapse-btn:hover {
  background: #f1f5f9;
  border-color: #cbd5e1;
}

/* Navigation list */
.sb-nav {
  display: flex;
  flex-direction: column;
  gap: .25rem;
  flex: 1;
}

.sb-item {
  display: flex;
  align-items: center;
  gap: .75rem;
  width: 100%;
  min-height: 40px;
  padding: .5rem .75rem;
  border-radius: .5rem;
  border: none;
  background: transparent;
  color: #1e3a8a;
  font-family: inherit;
  font-size: .875rem;
  font-weight: 500;
  line-height: 1.25;
  text-align: left;
  text-decoration: none;
  cursor: pointer;
  transition: background .15s ease, color .15s ease;
}

.sb-sidebar--collapsed .sb-item {
  justify-content: center;
  padding: .5rem;
}

.sb-item:hover:not(:disabled):not(.sb-item--active) {
  background: #eff6ff;
  color: #1e3a8a;
  text-decoration: none;
}

.sb-item--active,
.sb-item--active:hover {
  background: #1e3a8a;
  color: #ffffff;
  font-weight: 600;
  text-decoration: none;
}

.sb-item--disabled {
  opacity: .45;
  cursor: not-allowed;
}

.sb-item-icon {
  flex-shrink: 0;
  display: block;
}

.sb-item-label {
  flex: 1;
  min-width: 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.sb-icon-wrap {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.sb-dot {
  position: absolute;
  top: -2px;
  right: -2px;
  width: 8px;
  height: 8px;
  border-radius: 999px;
  background: #dc2626;
  border: 1.5px solid #ffffff;
}

.sb-badge {
  margin-left: auto;
  padding: .1rem .45rem;
  border-radius: 999px;
  background: #dc2626;
  color: #ffffff;
  font-size: .6875rem;
  font-weight: 700;
  line-height: 1.3;
  flex-shrink: 0;
}

/* Footer: User profile + Separated Logout */
.sb-footer {
  margin-top: auto;
  padding-top: .75rem;
  border-top: 1px solid #e2e8f0;
  display: flex;
  flex-direction: column;
  gap: .5rem;
}

.sb-user {
  display: flex;
  align-items: center;
  gap: .625rem;
  padding: .375rem .5rem;
  min-width: 0;
}

.sb-sidebar--collapsed .sb-user {
  justify-content: center;
  padding: .375rem 0;
}

.sb-avatar {
  width: 32px;
  height: 32px;
  border-radius: 999px;
  background: #dbeafe;
  color: #1e3a8a;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: .8125rem;
  font-weight: 700;
  flex-shrink: 0;
}

.sb-user-meta {
  min-width: 0;
  flex: 1;
}

.sb-user-name {
  font-size: .84rem;
  font-weight: 600;
  color: #172b4d;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  line-height: 1.25;
}

.sb-user-role {
  font-size: .72rem;
  font-weight: 500;
  color: #64748b;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  line-height: 1.25;
}

.sb-logout-wrap {
  padding-top: .375rem;
  border-top: 1px solid #f1f5f9;
}

.sb-item--logout {
  color: #1e3a8a;
}

.sb-item--logout:hover:not(:disabled) {
  background: #fef2f2;
  color: #9b1c1c;
}

.sb-error {
  margin: .25rem .5rem 0;
  font-size: .75rem;
  color: #9b1c1c;
}

/* Mobile drawer controls */
.sb-mobile-toggle {
  display: none;
  position: fixed;
  top: .875rem;
  left: .875rem;
  z-index: 40;
  background: #ffffff;
  color: #1e3a8a;
  border: 1px solid #cbd5e1;
  padding: .45rem .75rem;
  border-radius: .5rem;
  cursor: pointer;
  align-items: center;
  gap: .4rem;
  font-size: .875rem;
  font-weight: 600;
  box-shadow: 0 1px 3px rgba(23, 43, 77, 0.08);
}

.sb-backdrop {
  display: none;
}

@media (max-width: 768px) {
  .sb-mobile-toggle {
    display: inline-flex;
  }
  .sb-collapse-btn {
    display: none;
  }
  .sb-sidebar,
  .sb-sidebar--collapsed {
    position: fixed;
    top: 0;
    left: 0;
    width: 260px;
    height: 100vh;
    height: 100dvh;
    padding: 4rem .75rem 1rem;
    transform: translateX(-100%);
    box-shadow: 0 24px 64px rgba(23, 43, 77, 0.15);
  }
  .sb-sidebar--open {
    transform: translateX(0);
  }
  .sb-backdrop {
    display: block;
    position: fixed;
    inset: 0;
    background: rgba(23, 43, 77, 0.45);
    z-index: 25;
  }
}
</style>
