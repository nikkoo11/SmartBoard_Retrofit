<script setup>
import { ref, onMounted } from 'vue'
import { Play, BookOpen, FileText, Download, RefreshCw, Calendar, Image } from 'lucide-vue-next'
import { api } from '../services/api.js'
import { useAuth } from '../composables/useAuth.js'
import { useRouter } from 'vue-router'

const { user } = useAuth()
const router = useRouter()

const loading = ref(true)
const error = ref('')
const sessions = ref([])
const courses = ref([])
const pdfs = ref([])
const refreshing = ref(false)

const statusCounts = ref({ draft: 0, capturing: 0, processing: 0, finalized: 0 })

function formatDate(s) {
  if (!s) return '—'
  try { return new Date(s).toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' }) } catch { return s }
}

const statusLabels = { draft: 'Draft', capturing: 'Capturing', processing: 'Processing', finalized: 'Finalized' }


async function fetchData() {
  loading.value = true
  error.value = ''
  try {
    const [sessionData, courseData, pdfData] = await Promise.all([api.sessions(), api.courses(), api.pdfs()])
    sessions.value = Array.isArray(sessionData) ? sessionData : sessionData.results
    courses.value = Array.isArray(courseData) ? courseData : courseData.results
    pdfs.value = Array.isArray(pdfData) ? pdfData : pdfData.results
    statusCounts.value = { draft: 0, capturing: 0, processing: 0, finalized: 0 }
    sessions.value.forEach(s => { if (statusCounts.value[s.status] !== undefined) statusCounts.value[s.status]++ })
  } catch {
    error.value = 'Failed to load dashboard data. Is the API running?'
  } finally {
    loading.value = false
  }
}

async function refresh() {
  refreshing.value = true
  try { await fetchData() } catch {}
  finally { refreshing.value = false }
}

function viewPdf(p) {
  window.open(`/api/pdfs/${p.id}/download/`, '_blank')
}
function downloadPdf(p) {
  const a = document.createElement('a')
  a.href = `/api/pdfs/${p.id}/download/?download=1`
  a.download = ''
  a.target = '_blank'
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
}

onMounted(fetchData)
</script>

<template>
  <div class="td-page">
    <!-- Page header -->
    <div class="page-header flex items-center justify-between">
      <div>
        <h1>Professor Dashboard</h1>
        <p>Manage your sessions, captures, and lesson materials.</p>
      </div>
      <div v-if="loading || refreshing" class="flex items-center gap-2 text-sm" style="color:var(--muted)">
        <span class="spinner" style="width:14px;height:14px;border-width:2px;"></span>
        {{ refreshing ? 'Updating…' : 'Loading…' }}
      </div>
    </div>

    <div v-if="error" class="alert alert-error">{{ error }}</div>

    <!-- Welcome -->
    <div v-if="user" class="card mb-6" style="padding:1.25rem 1.375rem; background:color-mix(in srgb,var(--accent) 8%,transparent); border-color:color-mix(in srgb,var(--accent) 30%,transparent);">
      <div style="display:flex; align-items:flex-start; gap:1rem;">
        <div style="width:40px;height:40px;border-radius:.5rem;background:var(--accent);color:var(--on-accent);display:flex;align-items:center;justify-content:center;flex-shrink:0;font-weight:700;font-size:1.125rem;">
          {{ (user.display_name || user.username || 'U').charAt(0).toUpperCase() }}
        </div>
        <div style="min-width:0;">
          <div style="font-size:.875rem; font-weight:600; color:var(--text);">{{ user.display_name || user.username }}</div>
          <div style="font-size:.8125rem; color:var(--muted);">Professor</div>
        </div>
      </div>
    </div>

    <!-- Quick actions -->
    <div class="card mb-6" style="padding:0; overflow:hidden;">
      <div style="padding:1rem 1.25rem; border-bottom:1px solid var(--border);">
        <h2 style="font-size:.9375rem; font-weight:600; color:var(--text); margin:0;">Quick Actions</h2>
      </div>
      <div style="padding:1rem 1.25rem;">
        <div style="display:flex; align-items:center; gap:.75rem;">
          <router-link to="/capture" class="btn btn-primary">
            <Play style="width:16px;height:16px;" />
            <span>Open Whiteboard Capture</span>
          </router-link>
          <span style="font-size:.8125rem; color:var(--muted); flex:1;">Start a new board capture session with your webcam or ESP32 button.</span>
          <button class="btn btn-secondary btn-sm" @click="refresh" :disabled="refreshing">
            <RefreshCw v-if="refreshing" style="width:12px;height:12px;animation:spin 1s linear infinite;" />
            <span v-else>Refresh</span>
          </button>
        </div>
      </div>
    </div>

    <!-- Session status breakdown -->
    <div v-if="!loading && !error" class="card mb-6" style="padding:1rem 1.25rem;">
      <div class="section-title mb-3">Status of listed sessions</div>
      <div class="grid grid-cols-2 sm:grid-cols-4 gap-3">
        <div style="text-align:center;">
          <div style="font-size:1.375rem; font-weight:700; color:var(--muted);">{{ statusCounts.draft }}</div>
          <div class="badge badge-draft" style="margin-top:.25rem;">Draft</div>
        </div>
        <div style="text-align:center;">
          <div style="font-size:1.375rem; font-weight:700; color:var(--warning);">{{ statusCounts.capturing }}</div>
          <div class="badge badge-capturing" style="margin-top:.25rem;">Capturing</div>
        </div>
        <div style="text-align:center;">
          <div style="font-size:1.375rem; font-weight:700; color:var(--accent);">{{ statusCounts.processing }}</div>
          <div class="badge badge-processing" style="margin-top:.25rem;">Processing</div>
        </div>
        <div style="text-align:center;">
          <div style="font-size:1.375rem; font-weight:700; color:var(--success);">{{ statusCounts.finalized }}</div>
          <div class="badge badge-finalized" style="margin-top:.25rem;">Finalized</div>
        </div>
      </div>
    </div>

    <!-- My Sessions -->
    <div v-if="!loading && !error" class="card mb-6" style="padding:0; overflow:hidden;">
      <div style="display:flex; align-items:center; justify-content:space-between; padding:1rem 1.25rem; border-bottom:1px solid var(--border);">
        <h2 style="font-size:.9375rem; font-weight:600; color:var(--text); margin:0;">My Sessions</h2>
        <router-link to="/sessions" style="font-size:.8125rem; color:var(--accent);">View all →</router-link>
      </div>

      <div v-if="sessions.length === 0" class="empty-state" style="padding:2rem 1rem;">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>
        <span>No sessions yet. <router-link to="/capture" style="color:var(--accent); text-decoration:underline;">Start capturing</router-link> to create your first session.</span>
      </div>

      <div v-else style="display:flex; flex-direction:column; gap:0;">
        <div v-for="s in sessions" :key="s.id" style="display:flex; align-items:center; justify-content:space-between; gap:.75rem; padding:.875rem 1.25rem; border-bottom:1px solid var(--border);">
          <div style="min-width:0; flex:1; cursor:pointer;" @click="router.push('/sessions/' + s.id)">
            <div style="font-size:.9375rem; font-weight:500; color:var(--text); overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">{{ s.title }}</div>
            <div style="font-size:.8125rem; color:var(--muted); margin-top:.125rem;">{{ s.course_code }} – {{ s.course_name }} &bull; {{ formatDate(s.date) }}</div>
          </div>
          <div style="flex-shrink:0; display:flex; align-items:center; gap:.5rem;">
            <span :class="'badge badge-' + s.status" style="font-size:.75rem;">{{ statusLabels[s.status] || s.status }}</span>
            <span v-if="s.pdf_count > 0" style="font-size:.75rem; color:var(--muted);">{{ s.pdf_count }} PDF{{ s.pdf_count > 1 ? 's' : '' }}</span>
          </div>
        </div>
      </div>
    </div>

    <!-- Recent PDFs -->
    <div v-if="!loading && !error" class="card mb-6" style="padding:0; overflow:hidden;">
      <div style="display:flex; align-items:center; justify-content:space-between; padding:1rem 1.25rem; border-bottom:1px solid var(--border);">
        <h2 style="font-size:.9375rem; font-weight:600; color:var(--text); margin:0;">Recent PDFs</h2>
        <router-link to="/archive" style="font-size:.8125rem; color:var(--accent);">View all →</router-link>
      </div>

      <div v-if="pdfs.length === 0" class="empty-state" style="padding:2rem 1rem;">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>
        <span>No PDFs generated yet.</span>
      </div>

      <ul v-else style="margin:0; padding:0; list-style:none; display:flex; flex-direction:column; gap:0;">
        <li v-for="p in pdfs.slice(0, 5)" :key="p.id" style="display:flex; align-items:center; justify-content:space-between; gap:1rem; padding:.875rem 1.25rem; border-bottom:1px solid var(--border);">
          <div style="min-width:0; flex:1;">
            <div style="font-size:.875rem; font-weight:500; color:var(--text); overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">{{ p.session_title || 'Untitled' }}</div>
            <div style="font-size:.8125rem; color:var(--muted); margin-top:.125rem;">{{ p.course_name || '—' }} &bull; {{ formatDate(p.created_at) }}</div>
          </div>
          <div style="display:flex; align-items:center; gap:.375rem; flex-shrink:0;">
            <button class="btn btn-secondary btn-sm" @click="viewPdf(p)" title="View PDF">
              <FileText style="width:13px;height:13px;" />
            </button>
            <button class="btn btn-secondary btn-sm" @click="downloadPdf(p)" title="Download PDF">
              <Download style="width:13px;height:13px;" />
            </button>
          </div>
        </li>
      </ul>
    </div>

    <!-- Teacher profile -->
    <div v-if="user" class="card" style="padding:0; overflow:hidden;">
      <div style="padding:1rem 1.25rem; border-bottom:1px solid var(--border);">
        <h2 style="font-size:.9375rem; font-weight:600; color:var(--text); margin:0;">Professor Profile</h2>
      </div>
      <div style="padding:1rem 1.25rem;">
        <div style="display:flex; flex-direction:column; gap:.5rem;">
          <div style="display:flex; align-items:center; gap:.75rem;">
            <span style="font-size:.8125rem; color:var(--muted); font-weight:600; min-width:100px;">Name</span>
            <span style="color:var(--text);">{{ user.display_name || user.username }}</span>
          </div>
          <div style="display:flex; align-items:center; gap:.75rem;">
            <span style="font-size:.8125rem; color:var(--muted); font-weight:600; min-width:100px;">Username</span>
            <span style="color:var(--text);">{{ user.username }}</span>
          </div>
          <div style="display:flex; align-items:center; gap:.75rem;">
            <span style="font-size:.8125rem; color:var(--muted); font-weight:600; min-width:100px;">Role</span>
            <span style="color:var(--text); font-size:.8125rem;">Professor</span>
          </div>
          <div style="display:flex; align-items:center; gap:.75rem;">
            <span style="font-size:.8125rem; color:var(--muted); font-weight:600; min-width:100px;">ID</span>
            <span style="color:var(--text); font-size:.8125rem; font-family:monospace;">{{ user.id }}</span>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.td-page {
  min-height: 100vh;
  padding: 1rem;
  display: flex;
  flex-direction: column;
  gap: 1rem;
  overflow-x: hidden;
}

.td-page .page-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 1rem;
  margin-bottom: 1rem;
}

.td-page .grid {
  display: grid;
}

.td-page .grid-cols-2 {
  grid-template-columns: repeat(2, 1fr);
  gap: 1rem;
}

.td-page .gap-4 {
  gap: 1rem;
}

.td-page .mb-6 {
  margin-bottom: 1.5rem;
}

@media (min-width: 768px) {
  .td-page .md\\:grid-cols-4 {
    grid-template-columns: repeat(4, 1fr);
  }
}
</style>
