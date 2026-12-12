<script setup>
import { computed, ref, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Search, FileText, Download, Trash2 } from 'lucide-vue-next'
import { API_BASE, api, request } from '../services/api.js'
import { useAuth } from '../composables/useAuth.js'

const { isStudent } = useAuth()

const route = useRoute()
const router = useRouter()
const courses = ref([])
const profileError = ref(false)
const courseId = computed(() => isStudent.value ? route.query.course_id : undefined)

async function loadCourses() {
  profileError.value = false
  try {
    const profile = await api.me()
    if (!Array.isArray(profile.enrollments)) throw new Error()
    courses.value = profile.enrollments
  } catch { profileError.value = true }
}

function selectCourse(event) {
  const query = { ...route.query }
  if (event.target.value) query.course_id = event.target.value
  else delete query.course_id
  router.push({ path: '/archive', query })
}

const pdfs            = ref([])
const pdfNext         = ref(null)
const sessions        = ref([])
const sessionsNext    = ref(null)
const search          = ref('')
const loading         = ref(true)
const authError        = ref(false)
const error            = ref('')
const selectedSession = ref('')
const generating      = ref(false)
const genMsg          = ref('')
const genErr          = ref('')

const requestId       = ref(0)

async function fetchPdfs() {
  const current = ++requestId.value
  loading.value = true; error.value = ''; authError.value = false
  pdfNext.value = null
  pdfs.value = []
  try {
    const params = new URLSearchParams()
    if (search.value.trim()) params.set('search', search.value.trim())
    if (courseId.value !== undefined) {
      if (typeof courseId.value !== 'string' || !/^[1-9]\d*$/.test(courseId.value)) {
        throw new Error('Invalid class selection. Select All Classes or another class.')
      }
      params.set('course_id', courseId.value)
    }
    const url = '/pdfs/' + (params.size ? '?' + params : '')
    const data = await request(url)
    if (current !== requestId.value) return
    const items = Array.isArray(data) ? data : (data.results || [])
    pdfs.value = items
    pdfNext.value = (data && !Array.isArray(data)) ? data.next : null
  } catch (e) {
    if (current !== requestId.value) return
    if (e && e.status === 401) authError.value = true
    error.value = e && e.message ? e.message : 'Failed to load PDFs. Is the API running?'
    pdfNext.value = null
  } finally {
    if (current === requestId.value) loading.value = false
  }
}

async function loadMorePdfs() {
  if (!pdfNext.value || loading.value) return
  const current = requestId.value
  loading.value = true
  try {
    const data = await request(pdfNext.value)
    if (current !== requestId.value) return
    const items = Array.isArray(data) ? data : (data.results || [])
    pdfs.value = pdfs.value.concat(items)
    pdfNext.value = (data && !Array.isArray(data)) ? data.next : null
  } catch { if (current === requestId.value) error.value = 'Failed to load more PDFs.' }
  finally { if (current === requestId.value) loading.value = false }
}

async function fetchSessions() {
  try {
    const data = await request('/sessions/')
    sessions.value = Array.isArray(data) ? data : (data.results || [])
    sessionsNext.value = (data && !Array.isArray(data)) ? data.next : null
  } catch { sessions.value = [] }
}

async function generatePdf() {
  if (!selectedSession.value) return
  generating.value = true; genMsg.value = ''; genErr.value = ''
  try {
    await api.generatePdf(selectedSession.value)
    genMsg.value = 'PDF generated successfully.'
    try { await fetchPdfs() } catch {}
    error.value = ''
    authError.value = false
  } catch (e) {
    genErr.value = e.message || 'Failed to generate PDF'
  } finally { generating.value = false }
}

async function deletePdf(p) {
  if (!confirm('Delete this PDF?')) return
  try {
    await api.deletePdf(p.id)
    await fetchPdfs()
  } catch { error.value = 'Failed to delete PDF' }
}

function pdfDownloadUrl(p, download = false) {
  const apiBase = API_BASE.replace(/\/+$/, '')
  const url = new URL(`${apiBase}/pdfs/${p.id}/download/`)
  if (download) url.searchParams.set('download', '1')
  return url.toString()
}

function viewPdf(p) {
  window.open(pdfDownloadUrl(p), '_blank', 'noopener')
}
function downloadPdf(p) {
  const a = document.createElement('a')
  a.href = pdfDownloadUrl(p, true)
  a.download = ''
  a.target = '_blank'
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
}

function formatDate(s) {
  if (!s) return '—'
  try { return new Date(s).toLocaleDateString(undefined, { year:'numeric', month:'short', day:'numeric' }) } catch { return s }
}

watch(courseId, fetchPdfs)
onMounted(() => {
  if (isStudent.value) loadCourses()
  else fetchSessions()
  fetchPdfs()
})
</script>

<template>
  <div>
    <div class="page-header">
      <h1>{{ isStudent ? 'Learning Materials' : 'PDF Archive' }}</h1>
      <p v-if="!isStudent">View, download, and manage generated session PDFs.</p>
    </div>

    <!-- Generate PDF panel -->
    <div v-if="!isStudent" class="card mb-4">
      <div class="section-title">Generate PDF from session</div>
      <div style="display:flex; flex-wrap:wrap; align-items:center; gap:.625rem; margin-bottom:.625rem;">
        <select v-model="selectedSession" style="flex:1; min-width:200px; max-width:400px;">
          <option value="">Select a session…</option>
          <option v-for="s in sessions" :key="s.id" :value="s.id">{{ s.course_code }} – {{ s.title }} ({{ s.date }})</option>
        </select>
        <button class="btn btn-primary" @click="generatePdf" :disabled="!selectedSession || generating">
          <span v-if="generating" class="spinner" style="width:14px;height:14px;border-width:2px;"></span>
          {{ generating ? 'Generating…' : 'Generate PDF' }}
        </button>
      </div>
      <div v-if="genMsg" class="alert alert-success" style="margin-bottom:0;">{{ genMsg }}</div>
      <div v-if="genErr" class="alert alert-error" style="margin-bottom:0;">{{ genErr }}</div>
    </div>

    <div v-if="isStudent" class="class-filter">
      <label for="material-class">Class</label>
      <select id="material-class" :value="courseId === undefined ? '' : String(courseId || 'invalid')" @change="selectCourse">
        <option value="">All Classes</option>
        <option v-if="courseId !== undefined && !courses.some(c => String(c.id) === courseId)" :value="String(courseId || 'invalid')" disabled>Unavailable class</option>
        <option v-for="course in courses" :key="course.id" :value="String(course.id)">
          {{ course.code }} · {{ course.name }} · {{ course.year_level }} {{ course.section }} · #{{ course.id }}
        </option>
      </select>
      <p v-if="profileError" role="alert">Classes could not be loaded. <button @click="loadCourses">Retry</button></p>
    </div>
    <!-- Search -->
    <div style="position:relative; max-width:320px; margin-bottom:1.25rem;">
      <Search style="position:absolute;left:.625rem;top:50%;transform:translateY(-50%);width:14px;height:14px;color:var(--muted);pointer-events:none;" />
      <input v-model="search" @input="fetchPdfs" placeholder="Search by session or course…" style="padding-left:2rem;" />
    </div>

    <div v-if="error" class="alert alert-error">{{ error }}</div>
    <div v-if="authError" class="alert alert-error">Please log in to view PDFs.</div>
    <div v-if="error || authError" style="margin-bottom:1rem;">
      <button class="btn btn-secondary btn-sm" @click="fetchPdfs" :disabled="loading">Retry</button>
    </div>

    <div v-if="loading" class="flex items-center gap-2" style="color:var(--muted); font-size:.875rem; margin-bottom:1rem;">
      <span class="spinner"></span> Loading PDFs…
    </div>

    <div v-else-if="!error && !authError && pdfs.length === 0" class="card">
      <div class="empty-state">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>
        <span v-if="isStudent">No learning materials match this selection.</span>
        <span v-else>No PDFs yet. Generate one from a session that has captures with extracted text.</span>
      </div>
    </div>

    <div v-else class="card" style="padding:0; overflow:hidden;">
      <div style="overflow-x:auto;">
        <table>
          <thead>
            <tr>
              <th>Course</th>
              <th>Session</th>
              <th>Created</th>
              <th style="text-align:right;">Actions</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="p in pdfs" :key="p.id">
              <td style="color:var(--text); font-weight:500;">{{ p.course_name || '—' }}</td>
              <td style="color:var(--muted);">{{ p.session_title || '—' }}</td>
              <td style="color:var(--muted); white-space:nowrap;">{{ formatDate(p.created_at) }}</td>
              <td style="text-align:right;">
                <div style="display:inline-flex; align-items:center; gap:.375rem;">
                  <button class="btn btn-secondary btn-sm" @click="viewPdf(p)">
                    <FileText style="width:13px;height:13px;" /> View
                  </button>
                  <button class="btn btn-secondary btn-sm" @click="downloadPdf(p)">
                    <Download style="width:13px;height:13px;" /> Download
                  </button>
                  <button
                    v-if="!isStudent"
                    class="btn btn-ghost"
                    @click="deletePdf(p)"
                    title="Delete"
                    style="color:var(--danger);"
                  >
                    <Trash2 style="width:15px;height:15px;" />
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
    <div v-if="pdfNext" style="margin-top:1rem;">
      <button class="btn btn-secondary btn-sm" @click="loadMorePdfs" :disabled="loading">Load more</button>
    </div>
  </div>
</template>

<style scoped>
.class-filter { display: grid; gap: .35rem; margin-bottom: 1rem; max-width: 28rem; }
.class-filter select { max-width: 100%; min-width: 0; }
</style>
