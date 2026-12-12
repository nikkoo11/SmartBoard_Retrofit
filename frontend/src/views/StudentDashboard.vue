<script setup>
import { ref, onMounted } from 'vue'
import { ArrowRight, BookOpen, Download, FileText, RefreshCw, Bot } from 'lucide-vue-next'
import { api, API_BASE } from '../services/api.js'

const loading = ref(true)
const error = ref('')
const classes = ref([])
const identity = ref('')
const total = ref(null)
const profileState = ref('loading')
async function loadEnrollment() {
  profileState.value = 'loading'
  try {
    const profile = await api.me()
    if (profile.role !== 'student' || !Array.isArray(profile.enrollments)) throw new Error()
    classes.value = profile.enrollments
    identity.value = profile.display_name || profile.username || ''
    profileState.value = 'ready'
  } catch {
    profileState.value = 'error'
  }
}

function refresh() {
  return Promise.all([loadEnrollment(), fetchData()])
}
const pdfs = ref([])
const pdfBase = API_BASE.replace(/\/+$/, '') + '/pdfs/'

function formatDate(s) {
  if (!s) return '—'
  try { return new Date(s).toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' }) } catch { return s }
}


async function fetchData() {
  loading.value = true
  error.value = ''
  try {
    const data = await api.pdfs()
    const list = Array.isArray(data) ? data : data.results
    if (!Array.isArray(list)) throw new Error('Invalid materials list')
    pdfs.value = list.slice(0, 5)
    total.value = Number.isSafeInteger(data.count) && data.count >= 0 ? data.count : null
  } catch {
    error.value = 'Learning materials are unavailable. Please retry.'
  } finally {
    loading.value = false
  }
}

onMounted(refresh)
</script>

<template>
  <div class="student-home">
    <header class="heading">
      <div>
        <h1>Student Dashboard</h1>
        <p>Welcome{{ identity ? ', ' + identity : '' }}.</p>
      </div>
      <button class="btn control" :disabled="loading || profileState === 'loading'" @click="refresh">
        <RefreshCw aria-hidden="true" /> Refresh
      </button>
    </header>

    <section class="section-card" aria-labelledby="classes-title">
      <div>
        <BookOpen class="section-icon" aria-hidden="true" />
        <h2 id="classes-title">Enrolled classes</h2>
        <p v-if="profileState === 'loading'" role="status">Loading classes...</p>
        <p v-else-if="profileState === 'error'" role="alert">Classes are unavailable.
          <button class="btn control" @click="loadEnrollment">Retry</button>
        </p>
        <p v-else>{{ classes.length }}</p>
      </div>
      <div>
        <FileText class="section-icon" aria-hidden="true" />
        <h2>Learning materials</h2>
        <p v-if="loading">Loading…</p>
        <p v-else-if="error || total === null">Total unavailable</p>
        <p v-else>{{ total }}</p>
      </div>
    </section>

    <nav class="quick" aria-label="Student quick actions">
      <RouterLink to="/student/classes"><BookOpen /> My Classes</RouterLink>
      <RouterLink to="/student/classes#join-class">Join Class</RouterLink>
      <RouterLink to="/archive"><FileText /> Learning Materials</RouterLink>
      <RouterLink to="/assistant"><Bot /> AI Study Assistant</RouterLink>
    </nav>

    <section class="materials" aria-labelledby="materials-title">
      <div class="heading">
        <h2 id="materials-title">Recent learning materials</h2>
        <RouterLink class="archive" to="/archive" aria-label="View all learning materials">
          View all <ArrowRight aria-hidden="true" />
        </RouterLink>
      </div>

      <p v-if="loading" class="notice" role="status">Loading materials…</p>
      <div v-else-if="error" class="notice">
        <span role="alert">{{ error }}</span>
        <button class="btn control" @click="fetchData">Retry</button>
      </div>
      <p v-else-if="!pdfs.length" class="notice" role="status">
        No learning materials are available to you yet.
      </p>
      <ul v-else>
        <li v-for="pdf in pdfs" :key="pdf.id">
          <div class="document">
            <span class="file-icon"><FileText aria-hidden="true" /></span>
            <div>
              <h3>{{ pdf.session_title || 'Untitled PDF' }}</h3>
              <p>{{ [pdf.course_name, pdf.created_at && formatDate(pdf.created_at)].filter(Boolean).join(' · ') }}</p>
            </div>
          </div>
          <div class="actions">
            <a class="btn control" :href="pdfBase + pdf.id + '/download/'" target="_blank" rel="noopener"
              :aria-label="'View PDF: ' + (pdf.session_title || 'Untitled PDF')">View</a>
            <a class="btn control" :href="pdfBase + pdf.id + '/download/?download=1'" download
              :aria-label="'Download PDF: ' + (pdf.session_title || 'Untitled PDF')">
              <Download aria-hidden="true" /> Download
            </a>
          </div>
        </li>
      </ul>
    </section>
  </div>
</template>

<style scoped>
.student-home { display: grid; gap: 20px; color: #11253f; overflow-wrap: anywhere; }
h1, h2, h3, p, ul { margin: 0; }
h1 { font-size: 1.75rem; line-height: 1.25; }
h2 { font-size: 1.125rem; }
h3 { font-size: .9375rem; }
p { color: #50637a; }
.heading, .actions, .archive, .document, li, .notice { display: flex; align-items: center; gap: .65rem; }
.heading, li { justify-content: space-between; }
.heading p, .section-card p { margin-top: .4rem; }
.student-home svg { width: 1.1rem; height: 1.1rem; flex-shrink: 0; }
.btn { min-height: 40px; white-space: nowrap; }
.control { color: #305982; border: 1px solid #adbdcd; background: white; }
.control:hover { background: #edf3f9; }
.section-card, .materials { border-radius: 12px; }
.section-card {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 20rem), 1fr));
  gap: 1.25rem 2rem; align-items: center; padding: clamp(20px, 3vw, 32px); background: #11253f; color: white;
}
.section-card .section-icon { width: 1.55rem; height: 1.55rem; margin-bottom: .5rem; }
.section-card h2 { color: white; font-size: 1.4rem; }
.section-card p { color: #d8e6f4; }
input { min-width: 0; min-height: 44px; background: white; color: #11253f; border: 1px solid #adbdcd; }
input::placeholder { color: #596d80; opacity: 1; }
.materials { min-width: 0; padding: 20px; border: 1px solid #d9e2ec; background: white; }
.archive { color: #305982; font-weight: 600; min-height: 40px; }
.archive:hover { text-decoration: underline; }
.notice { flex-wrap: wrap; padding: .8rem 1rem; border-radius: 8px; background: #f3f6fa; color: #50637a; }
ul { list-style: none; padding: 0; }
li { border-top: 1px solid #e2e8f0; padding: .875rem 0; }
li:last-child { padding-bottom: 0; }
.document { min-width: 0; }
.document p { font-size: .8125rem; }
.file-icon { display: grid; place-items: center; flex: none; width: 2.5rem; height: 2.75rem; background: #edf3f9; color: #305982; border-radius: 8px; }
.student-home :focus-visible { outline: 3px solid #518cc4; outline-offset: 3px; }
@media (max-width: 600px) {
  .student-home { gap: 16px; }
  .materials { padding: 16px; }
  .heading { flex-wrap: wrap; }
  li { flex-direction: column; align-items: flex-start; }
  .actions { margin-top: .2rem; }
  .btn { min-height: 44px; }
}
.quick { display:flex; flex-wrap:wrap; gap:.65rem; }
.quick a { display:inline-flex; align-items:center; gap:.4rem; min-height:44px; padding:.5rem .85rem; border:1px solid #d9e2ec; background:white; border-radius:8px; color:#305982; font-weight:600; }
.section-card p { font-size:1.25rem; }
</style>
