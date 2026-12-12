<script setup>
import { ref, onMounted, computed, watch, nextTick } from 'vue'
import { useRoute } from 'vue-router'
import { ArrowRight, BookOpen, Download, FileText, RefreshCw, Search } from 'lucide-vue-next'
import { api, API_BASE } from '../services/api.js'

const loading = ref(true)
const error = ref('')
const route = useRoute()
const joinedCourse = ref(null)
const profileState = ref('loading')
async function loadEnrollment() {
  profileState.value = 'loading'
  try {
    const profile = await api.me()
    if (profile.role !== 'student' || (profile.enrollment !== null && !profile.enrollment?.id)) throw new Error()
    joinedCourse.value = profile.enrollment
    profileState.value = 'ready'
  } catch {
    profileState.value = 'error'
  }
}

function refresh() {
  return Promise.all([loadEnrollment(), fetchData()])
}
const sectionPanel = ref(null)
function focusSection() {
  if (route.hash === '#my-section') nextTick(() => sectionPanel.value?.focus())
}
watch(() => route.hash, focusSection)
onMounted(focusSection)
const pdfs = ref([])
const search = ref('')
const pdfBase = API_BASE.replace(/\/+$/, '') + '/pdfs/'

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
    const list = Array.isArray(data) ? data : data.results
    if (!Array.isArray(list)) throw new Error('Invalid materials list')
    pdfs.value = list
  } catch {
    error.value = 'Learning materials are unavailable. Please retry.'
  } finally {
    loading.value = false
  }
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
    // The new enrollment may make more materials available.
    await refresh()
    enrollmentLoading.value = false
    enrollmentCode.value = ''
  } catch (err) {
    enrollmentLoading.value = false
    enrollmentError.value = err && err.message ? err.message : 'Enrollment failed. Please try again.'
  }
}

onMounted(refresh)
</script>

<template>
  <div class="student-home">
    <header class="heading">
      <div>
        <h1>Student Dashboard</h1>
        <p>Your classroom learning workspace.</p>
      </div>
      <button class="btn control" :disabled="loading || profileState === 'loading' || enrollmentLoading" @click="refresh">
        <RefreshCw aria-hidden="true" /> Refresh
      </button>
    </header>

    <section id="my-section" ref="sectionPanel" class="section-card" tabindex="-1" aria-labelledby="section-title">
      <div>
        <BookOpen class="section-icon" aria-hidden="true" />
        <h2 id="section-title">{{ joinedCourse ? 'My Section' : 'My Section / Join Section' }}</h2>
        <p v-if="profileState === 'loading'" role="status">Loading enrollment…</p>
        <p v-else-if="profileState === 'error'" role="alert">Enrollment details are unavailable.
          <button class="btn control" @click="loadEnrollment">Retry</button>
        </p>
        <p v-else-if="joinedCourse">{{ [joinedCourse.code, joinedCourse.name, joinedCourse.year_level, joinedCourse.section].filter(Boolean).join(' · ') }}</p>
        <p v-else id="join-hint">To join a section, enter the code from your professor or administrator.</p>
      </div>
      <form v-if="profileState === 'ready' && !joinedCourse" novalidate @submit.prevent="handleJoinSection">
        <label for="join-section-code">Enrollment code</label>
        <div class="form-controls">
          <input id="join-section-code" v-model="enrollmentCode" type="text" name="code"
            required :disabled="enrollmentLoading" aria-describedby="join-hint"
            placeholder="Enter enrollment code" />
          <button type="submit" class="btn join" :disabled="enrollmentLoading || !enrollmentCode">
            {{ enrollmentLoading ? 'Joining…' : 'Join Section' }}
          </button>
        </div>
      </form>
      <p v-if="enrollmentError" class="feedback failure" role="alert">{{ enrollmentError }}</p>
      <p v-if="enrollmentSuccess" class="feedback success" role="status">{{ enrollmentSuccess }}</p>
    </section>

    <section class="materials" aria-labelledby="materials-title">
      <div class="heading">
        <h2 id="materials-title">Learning Materials</h2>
        <RouterLink class="archive" to="/archive" aria-label="View all learning materials">
          View all <ArrowRight aria-hidden="true" />
        </RouterLink>
      </div>
      <div class="search-box">
        <Search aria-hidden="true" />
        <input v-model="search" type="search" aria-label="Search learning materials" placeholder="Search by lesson or course" />
      </div>

      <p v-if="loading" class="notice" role="status">Loading materials…</p>
      <div v-else-if="error" class="notice">
        <span role="alert">{{ error }}</span>
        <button class="btn control" @click="fetchData">Retry</button>
      </div>
      <p v-else-if="!filteredPdfs.length" class="notice" role="status">
        {{ pdfs.length ? 'No materials match your search.' : 'No learning materials are available to you yet.' }}
      </p>
      <ul v-else>
        <li v-for="pdf in filteredPdfs" :key="pdf.id">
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
.heading, .form-controls, .actions, .archive, .document, li, .notice { display: flex; align-items: center; gap: .65rem; }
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
.section-card label { display: block; font-size: .875rem; font-weight: 600; margin-bottom: .4rem; }
input { min-width: 0; min-height: 44px; background: white; color: #11253f; border: 1px solid #adbdcd; }
input::placeholder { color: #596d80; opacity: 1; }
.join { min-height: 44px; background: #e2edfa; color: #11253f; }
.join:hover:enabled { background: white; }
.join:disabled { opacity: .7; }
.section-card .feedback { grid-column: 1 / -1; margin: 0; padding: .6rem .85rem; border-radius: 6px; }
.section-card .failure { color: #782626; background: #ffebeb; }
.section-card .success { color: #14513b; background: #e0f5e9; }
.materials { min-width: 0; padding: 20px; border: 1px solid #d9e2ec; background: white; }
.archive { color: #305982; font-weight: 600; min-height: 40px; }
.archive:hover { text-decoration: underline; }
.search-box { position: relative; margin: .75rem 0 1rem; }
.search-box svg { position: absolute; left: .85rem; top: 50%; transform: translateY(-50%); color: #50637a; pointer-events: none; }
.search-box input { width: 100%; padding-left: 2.5rem; }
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
</style>
