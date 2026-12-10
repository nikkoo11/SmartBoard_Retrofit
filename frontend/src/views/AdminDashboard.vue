<script setup>
import { ref, onMounted } from 'vue'
import {
  Users, User, Calendar, FileText, Download, RefreshCw,
  Shield, Server, ChevronRight, Check, X
} from 'lucide-vue-next'
import { api } from '../services/api.js'
import { useAuth } from '../composables/useAuth.js'

const { user } = useAuth()

const loading = ref(true)
const refreshing = ref(false)
const error = ref('')

// Stats
const pendingTeachersCount = ref(0)
const totalTeachersCount = ref(0)

// Pending professors list for approvals card
const pendingTeachers = ref([])
const pendingLoading = ref(false)
const pendingError = ref(null)
const pendingSuccess = ref(null)

// Sessions table data
const sessions = ref([])
const statusCounts = ref({ draft: 0, capturing: 0, processing: 0, finalized: 0 })
const statusLabels = { draft: 'Draft', capturing: 'Capturing', processing: 'Processing', finalized: 'Finalized' }

function formatDate(s) {
  if (!s) return '—'
  try { return new Date(s).toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' }) } catch { return s }
}

async function fetchStats() {
  error.value = ''
  try {
    const [ptRes, ttRes, sRes] = await Promise.all([
      api.teacherApprovals(),
      api.teachers(),
      api.sessions(),
    ])
    const pt = Array.isArray(ptRes) ? ptRes : (ptRes.results || [])
    const tt = Array.isArray(ttRes) ? ttRes : (ttRes.results || [])
    const ss = Array.isArray(sRes) ? sRes : (sRes.results || [])
    pendingTeachers.value = pt
    pendingTeachersCount.value = ptRes.count ?? pt.length
    totalTeachersCount.value = ttRes.count ?? tt.length
    sessions.value = ss
    statusCounts.value = { draft: 0, capturing: 0, processing: 0, finalized: 0 }
    sessions.value.forEach(s => { if (statusCounts.value[s.status] !== undefined) statusCounts.value[s.status]++ })
  } catch {
    error.value = 'Dashboard data is unavailable. Please retry.'
  }
}

const pendingApprovals = new Set()
const pendingRejections = new Set()

async function approveTeacher(id) {
  if (pendingApprovals.has(id)) return
  if (!window.confirm('Approve this professor registration? The professor will gain access to professor features after approval.')) return
  pendingApprovals.add(id)
  try {
    await api.approveTeacher(id)
    pendingSuccess.value = 'Professor approved successfully.'
    pendingError.value = null
    await fetchStats()
  } catch (err) {
    pendingError.value = err && err.message ? err.message : 'Failed to approve professor.'
  } finally {
    pendingApprovals.delete(id)
  }
}

async function rejectTeacher(id) {
  if (pendingRejections.has(id)) return
  if (!window.confirm('Reject this professor registration? The professor will not gain access to professor features.')) return
  pendingRejections.add(id)
  try {
    await api.rejectTeacher(id)
    pendingSuccess.value = 'Professor rejected successfully.'
    pendingError.value = null
    await fetchStats()
  } catch (err) {
    pendingError.value = err && err.message ? err.message : 'Failed to reject professor.'
  } finally {
    pendingRejections.delete(id)
  }
}

async function refresh() {
  refreshing.value = true
  error.value = ''
  try {
    await fetchStats()
  } catch {
    error.value = 'Failed to load dashboard data. Is the API running?'
  } finally {
    refreshing.value = false
    loading.value = false
  }
}

onMounted(refresh)
</script>

<template>
  <div class="ad-page">
    <div class="ad-container">
      <!-- Header -->
      <div class="ad-header">
        <div class="ad-header-left">
          <h1 class="ad-title">Admin dashboard</h1>
          <div class="ad-links">
            <router-link to="/courses">Academic Management</router-link>
            <span class="ad-sep">·</span>
            <router-link to="/sessions">All Lesson Sessions</router-link>
            <span class="ad-sep">·</span>
            <router-link to="/settings">System Settings</router-link>
          </div>
        </div>
        <div v-if="loading || refreshing" class="ad-loading">
          <span class="spinner" style="width:14px;height:14px;border-width:2px;"></span>
          {{ refreshing ? 'Updating…' : 'Loading…' }}
        </div>
      </div>

      <div v-if="error" class="ad-error">{{ error }} <button type="button" @click="refresh">Retry</button></div>

      <!-- Stat cards -->
      <div v-if="!loading && !error" class="ad-stats">
        <div class="ad-stat-card">
          <div class="ad-stat-row">
            <div class="ad-stat-label">Pending professors</div>
            <div class="ad-stat-value">{{ pendingTeachersCount }}</div>
            <div class="ad-stat-icon"><Users /></div>
          </div>
        </div>
        <div class="ad-stat-card">
          <div class="ad-stat-row">
            <div class="ad-stat-label">Total professors</div>
            <div class="ad-stat-value">{{ totalTeachersCount }}</div>
            <div class="ad-stat-icon"><User /></div>
          </div>
        </div>
      </div>

      <!-- Approvals -->
      <div v-if="!loading && !error">
        <!-- Pending professor approvals (left, wider) -->
        <div class="ad-card">
          <div class="ad-card-header">
            <div>
              <h2 class="ad-card-title">Pending professor approvals</h2>
              <p class="ad-card-sub">Review and approve or reject professor registrations.</p>
            </div>
            <router-link to="/admin/teacher-approvals" class="ad-view-all">
              View all <span class="ad-arrow">›</span>
            </router-link>
          </div>

          <div v-if="pendingLoading" class="ad-empty">
            <span class="spinner" style="width:16px;height:16px;border-width:2px;"></span>
            <span class="ad-empty-text">Loading pending teachers…</span>
          </div>

          <div v-else-if="pendingTeachers.length === 0" class="ad-empty">
            <Users class="ad-empty-icon" />
            <p class="ad-empty-text">No pending professors.</p>
          </div>

          <div v-else class="ad-teacher-list">
            <div v-for="t in pendingTeachers" :key="t.id" class="ad-teacher-row">
              <div class="ad-teacher-info">
                <p class="ad-teacher-name">{{ t.full_name || t.username }}</p>
                <p class="ad-teacher-email">{{ t.email }}</p>
                <p class="ad-teacher-meta">Registered {{ formatDate(t.created_at) }} • ID: {{ t.id }}</p>
              </div>
              <div class="ad-teacher-actions">
                <button
                  class="ad-btn ad-btn-approve"
                  :disabled="pendingApprovals.has(t.id)"
                  @click="approveTeacher(t.id)"
                >
                  {{ pendingApprovals.has(t.id) ? 'Approving…' : 'Approve' }}
                </button>
                <button
                  class="ad-btn ad-btn-reject"
                  :disabled="pendingRejections.has(t.id)"
                  @click="rejectTeacher(t.id)"
                >
                  {{ pendingRejections.has(t.id) ? 'Rejecting…' : 'Reject' }}
                </button>
              </div>
            </div>
          </div>

          <div v-if="pendingError" class="ad-error-inline">{{ pendingError }}</div>
          <div v-if="pendingSuccess" class="ad-success-inline">{{ pendingSuccess }}</div>
        </div>

      </div>

      <!-- Sessions -->
      <div v-if="!loading && !error" class="ad-card">
        <div class="ad-card-header">
          <div>
            <h2 class="ad-card-title">All Lesson Sessions</h2>
            <p class="ad-card-sub">Recent lesson sessions</p>
          </div>
        </div>

        <div v-if="sessions.length === 0" class="ad-empty">
          <FileText class="ad-empty-icon" />
          <p class="ad-empty-text">No sessions found.</p>
        </div>

        <div v-else class="ad-session-list">
          <div v-for="s in sessions" :key="s.id" class="ad-session-row">
            <div class="ad-session-info" @click="() => {}">
              <p class="ad-session-title">{{ s.title }}</p>
              <p class="ad-session-meta">{{ s.course_code }} – {{ s.course_name }} &bull; {{ formatDate(s.date) }} &bull; Owner: {{ s.owner_id || '—' }}</p>
            </div>
            <div class="ad-session-status">
              <span class="ad-badge" :class="s.status === 'draft' ? 'ad-badge-draft' : s.status === 'capturing' ? 'ad-badge-capturing' : s.status === 'processing' ? 'ad-badge-processing' : 'ad-badge-finalized'">
                {{ statusLabels[s.status] || s.status }}
              </span>
              <span v-if="s.pdf_count > 0" class="ad-pdf-count">{{ s.pdf_count }} PDF{{ s.pdf_count > 1 ? 's' : '' }}</span>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.ad-page {
  background: #f5f7fb;
  color: #0f172a;
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-height: 100vh;
  box-sizing: border-box;
  overflow-x: hidden;
}

.ad-container {
  max-width: 100%;
}

.ad-header {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.ad-header-left {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.ad-title {
  margin: 0;
  font-size: 24px;
  font-weight: 700;
  color: #0f2a5c;
}

.ad-links {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
  align-items: center;
}

.ad-links a,
.ad-links router-link {
  color: #0f2a5c;
  text-decoration: none;
  font-size: 14px;
}

.ad-links a:hover,
.ad-links router-link:hover {
  text-decoration: underline;
}

.ad-sep {
  color: #9ca3af;
}

.ad-loading {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  color: #6b7280;
}

.ad-error {
  margin-top: 4px;
  padding: 8px 12px;
  border-radius: 12px;
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #991b1b;
  font-size: 14px;
}

/* Stat cards */
.ad-stats {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 14px;
}

.ad-stat-card {
  background: #ffffff;
  border: 1px solid #dde3ee;
  border-radius: 12px;
  padding: 16px;
  box-shadow: 0 1px 3px rgba(0,0,0,0.04);
}

.ad-stat-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.ad-stat-label {
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.06em;
  text-transform: uppercase;
  color: #475569;
  margin-bottom: 4px;
}

.ad-stat-value {
  font-size: 32px;
  font-weight: 700;
  line-height: 1;
  color: #0f2a5c;
}

.ad-stat-icon {
  width: 40px;
  height: 40px;
  border-radius: 8px;
  background: #eef2ff;
  display: flex;
  align-items: center;
  justify-content: center;
}

.ad-stat-icon muted,
.ad-stat-icon.muted {
  background: #f3f4f6;
}

.ad-stat-icon muted Users,
.ad-stat-icon.muted Users,
.ad-stat-icon muted User,
.ad-stat-icon.muted User,
.ad-stat-icon muted Calendar,
.ad-stat-icon.muted Calendar {
  color: #9ca3af;
}

/* Two-card grid */
.ad-grid {
  display: grid;
  grid-template-columns: 2fr 1fr;
  gap: 14px;
}

/* Cards */
.ad-card {
  background: #ffffff;
  border: 1px solid #dde3ee;
  border-radius: 12px;
  overflow: hidden;
  box-shadow: 0 1px 3px rgba(0,0,0,0.04);
}

.ad-card-header {
  padding: 16px;
  border-bottom: 1px solid #dde3ee;
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.ad-card-header > div {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.ad-card-title {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
  color: #0f2a5c;
}

.ad-card-sub {
  margin: 0;
  font-size: 13px;
  color: #475569;
}

.ad-view-all {
  font-size: 13px;
  color: #0f2a5c;
  text-decoration: none;
  display: flex;
  align-items: center;
  gap: 4px;
}

.ad-view-all:hover {
  text-decoration: underline;
}

.ad-arrow {
  font-size: 12px;
  line-height: 1;
}

/* Empty states */
.ad-empty {
  padding: 32px 24px;
  text-align: center;
  color: #6b7280;
}

.ad-empty-icon {
  width: 32px;
  height: 32px;
  opacity: 0.4;
  margin: 0 auto 8px;
  display: block;
}

.ad-empty-text {
  margin: 0;
  font-size: 14px;
}

/* Pending teacher rows */
.ad-teacher-list {
  display: flex;
  flex-direction: column;
}

.ad-teacher-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 16px;
  border-bottom: 1px solid #dde3ee;
  cursor: default;
}

.ad-teacher-row:last-child {
  border-bottom: none;
}

.ad-teacher-info {
  min-width: 0;
  flex: 1;
}

.ad-teacher-name {
  margin: 0;
  font-size: 14px;
  font-weight: 500;
  color: #0f172a;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ad-teacher-email {
  margin: 2px 0 0;
  font-size: 12px;
  color: #6b7280;
}

.ad-teacher-meta {
  margin: 2px 0 0;
  font-size: 12px;
  color: #6b7280;
}

.ad-teacher-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

/* Buttons */
.ad-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 6px 12px;
  border-radius: 8px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  border: none;
  transition: background 0.15s, opacity 0.15s;
}

.ad-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.ad-btn-approve {
  background: #0f2a5c !important;
  color: #ffffff !important;
}

.ad-btn-approve:hover:not(:disabled) {
  background: #1e3a8a !important;
}

.ad-btn-reject {
  background: #ffffff !important;
  color: #991b1b !important;
  border: 1px solid #fecaca !important;
}

.ad-btn-reject:hover:not(:disabled) {
  background: #fef2f2 !important;
}

/* Inline messages */
.ad-error-inline {
  padding: 8px 16px;
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #991b1b;
  font-size: 13px;
  margin-top: 12px;
}

.ad-success-inline {
  padding: 8px 16px;
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
  color: #166534;
  font-size: 13px;
  margin-top: 12px;
}

/* System status */
.ad-status-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.ad-status-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px;
  border-radius: 8px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
}

.ad-status-info {
  display: flex;
  align-items: center;
  gap: 10px;
  flex: 1;
}

.ad-status-icon {
  width: 32px;
  height: 32px;
  border-radius: 8px;
  background: #f3f4f6;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.ad-status-icon muted,
.ad-status-icon.muted {
  color: #6b7280;
}

.ad-status-info > div {
  display: flex;
  flex-direction: column;
}

.ad-status-label {
  margin: 0;
  font-size: 13px;
  font-weight: 500;
  color: #0f172a;
}

.ad-status-desc {
  margin: 2px 0 0;
  font-size: 11px;
  color: #6b7280;
}

.ad-status-value {
  font-size: 12px;
  font-weight: 600;
  padding: 4px 8px;
  border-radius: 999px;
}

.ad-status-connected {
  background: #dcfce7;
  color: #166534;
}

.ad-status-disconnected {
  background: #fef2f2;
  color: #991b1b;
}

.ad-status-unknown {
  background: #f3f4f6;
  color: #6b7280;
}

/* Sessions table */
.ad-session-list {
  display: flex;
  flex-direction: column;
}

.ad-session-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 16px;
  border-bottom: 1px solid #dde3ee;
}

.ad-session-row:last-child {
  border-bottom: none;
}

.ad-session-info {
  min-width: 0;
  flex: 1;
  cursor: default;
}

.ad-session-title {
  margin: 0;
  font-size: 14px;
  font-weight: 500;
  color: #0f172a;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ad-session-meta {
  margin: 2px 0 0;
  font-size: 12px;
  color: #6b7280;
}

.ad-session-status {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.ad-badge {
  padding: 4px 8px;
  border-radius: 999px;
  font-size: 10px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.06em;
}

.ad-badge-draft { background: #f3f4f6; color: #6b7280; }
.ad-badge-capturing { background: #fef3c7; color: #92400e; }
.ad-badge-processing { background: #dbeafe; color: #1e40af; }
.ad-badge-finalized { background: #dcfce7; color: #166534; }

.ad-pdf-count {
  font-size: 12px;
  color: #6b7280;
}

/* Responsive */
@media (max-width: 899px) {
  .ad-stats {
    grid-template-columns: repeat(2, 1fr);
  }
  .ad-grid {
    grid-template-columns: 1fr;
  }
}
</style>
