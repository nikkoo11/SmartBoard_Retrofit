<script setup>
import { ref, onMounted, computed, watch, nextTick } from 'vue'
import { useRoute } from 'vue-router'
import { FileText, Download } from 'lucide-vue-next'
import { api } from '../services/api.js'
import { useAuth } from '../composables/useAuth.js'

const { user } = useAuth()

const loading = ref(true)
const error = ref('')
const route = useRoute()
const joinedCourse = ref(null)
const sectionPanel = ref(null)
function focusSection() {
  if (route.hash === '#my-section') nextTick(() => sectionPanel.value?.focus())
}
watch(() => route.hash, focusSection)
onMounted(focusSection)
const pdfs = ref([])
const search = ref('')
const refreshing = ref(false)

// Join Section state
const enrollmentCode = ref('')
const enrollmentLoading = ref(false)
const enrollmentError = ref(null)
const enrollmentSuccess = ref(null)

function formatDate(s) {
  if (!s) return '—'
  try { return new Date(s).toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' }) } catch { return s }
}

const filteredPdfs = computed(() => {
  const query = search.value.trim().toLowerCase()
  return pdfs.value.filter(p => [p.session_title, p.course_name].some(value => (value || '').toLowerCase().includes(query)))
})

async function fetchData() {
  loading.value = true
  error.value = ''
  try {
    const data = await api.pdfs()
    pdfs.value = Array.isArray(data) ? data : data.results
    if (!Array.isArray(pdfs.value)) throw new Error('Invalid materials list')
  } catch {
    error.value = 'Learning materials are unavailable. Please retry.'
  } finally {
    loading.value = false
  }
}

async function refresh() {
  refreshing.value = true
  try { await fetchData() } catch {}
  finally { refreshing.value = false }
}

// ---- Join Section -----------------------------------------------------------
async function handleJoinSection() {
  enrollmentError.value = null
  enrollmentSuccess.value = null
  if (enrollmentLoading.value) return

  const code = (enrollmentCode.value || '').trim()
  if (!code) {
    enrollmentError.value = 'Enrollment code is required.'
    return
  }

  enrollmentLoading.value = true
  try {
    const result = await api.joinSection({ code })
    joinedCourse.value = result.course
    enrollmentSuccess.value = 'Successfully enrolled in section.'
    enrollmentLoading.value = false
    // Refresh dashboard data so the newly joined section appears.
    await fetchData()
    enrollmentCode.value = ''
  } catch (err) {
    enrollmentLoading.value = false
    enrollmentError.value = err && err.message ? err.message : 'Enrollment failed. Please try again.'
  }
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
  <div class="sd-page">
    <!-- Page header -->
    <div class="page-header flex items-center justify-between">
      <div>
        <h1>Student Dashboard</h1>
        <p>Your section and learning materials.</p>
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
          <div style="font-size:.8125rem; color:var(--muted);">Student &bull; {{ user.role || 'student' }}</div>
        </div>
      </div>
    </div>

    <div class="flex items-center gap-2 mb-4">
      <input v-model="search" aria-label="Search learning materials" placeholder="Search materials by lesson or course" />
      <button class="btn btn-secondary" @click="refresh" :disabled="loading">Refresh</button>
    </div>


    <div class="card mb-6" style="padding:0; overflow:hidden;">
      <div style="display:flex; align-items:center; justify-content:space-between; padding:1rem 1.25rem; border-bottom:1px solid var(--border);">
        <h2 style="font-size:.9375rem; font-weight:600; color:var(--text); margin:0;">Learning Materials</h2>
        <p style="font-size:.8125rem; color:var(--muted); margin:0;">Download your lesson materials</p>
      </div>

      <p v-if="loading">Loading materials…</p>
      <p v-else-if="error" role="status">Materials could not be displayed.</p>
      <div v-else-if="!filteredPdfs.length" class="empty-state" style="padding:2rem 1rem;">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>
        <span>{{ pdfs.length ? 'No materials match your search.' : 'No learning materials are available to you yet.' }}</span>
      </div>

      <ul v-else style="margin:0; padding:0; list-style:none; display:flex; flex-direction:column; gap:0;">
        <li v-for="p in filteredPdfs" :key="p.id" style="display:flex; align-items:center; justify-content:space-between; gap:1rem; padding:.875rem 1.25rem; border-bottom:1px solid var(--border);">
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

    <div id="my-section" ref="sectionPanel" tabindex="-1" class="card mb-6" style="padding:0; overflow:hidden;">
      <div style="display:flex; align-items:center; justify-content:space-between; padding:1rem 1.25rem; border-bottom:1px solid var(--border);">
        <h2 style="font-size:.9375rem; font-weight:600; color:var(--text); margin:0;">My Section / Join Section</h2>
        <p style="font-size:.8125rem; color:var(--muted); margin:0;">{{ joinedCourse ? [joinedCourse.code, joinedCourse.name, joinedCourse.section].filter(Boolean).join(' · ') : 'If you are not enrolled, enter your section code.' }}</p>
      </div>
      <div style="padding:1rem 1.25rem;">
        <div v-if="enrollmentSuccess" class="alert alert-success" style="margin-bottom:1rem;">{{ enrollmentSuccess }}</div>
        <div v-if="enrollmentError" class="alert alert-error" style="margin-bottom:1rem;">{{ enrollmentError }}</div>
        <form v-if="!joinedCourse" @submit.prevent="handleJoinSection" class="login-form" novalidate>
          <div class="field">
            <label for="join-section-code" class="field-label">Enrollment Code</label>
            <input
              id="join-section-code"
              v-model="enrollmentCode"
              type="text"
              name="code"
              required
              class="field-input"
              :disabled="enrollmentLoading"
              placeholder="Enter enrollment code"
            />
          </div>
          <p style="font-size:.8125rem; color:var(--muted); margin:.25rem 0 1rem;">
            Enter the enrollment code provided by your professor or administrator.
          </p>
          <button
            type="submit"
            class="btn btn-primary"
            :disabled="enrollmentLoading || !enrollmentCode"
          >
            <span v-if="enrollmentLoading" class="spinner" style="width:14px;height:14px;border-width:2px;"></span>
            <span v-else>Join Section</span>
          </button>
        </form>
      </div>
    </div>

    <!-- Student profile -->
    <div v-if="user" class="card" style="padding:0; overflow:hidden;">
      <div style="padding:1rem 1.25rem; border-bottom:1px solid var(--border);">
        <h2 style="font-size:.9375rem; font-weight:600; color:var(--text); margin:0;">Student Profile</h2>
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
            <span style="color:var(--text); font-size:.8125rem;">{{ user.role || 'student' }}</span>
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
