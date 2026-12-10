<script setup>
import { computed, onMounted, ref } from 'vue'
import { ArrowRight, BookOpen, FileText, ScanLine } from 'lucide-vue-next'
import { api, API_BASE } from '../services/api.js'

function useDashboardList(request) {
  const rows = ref([])
  const state = ref('loading')
  async function load() {
    state.value = 'loading'
    try {
      const data = await request()
      const list = Array.isArray(data) ? data : data.results
      if (!Array.isArray(list)) throw new Error('Invalid list')
      rows.value = list
      state.value = 'ready'
    } catch {
      state.value = 'error'
    }
  }
  onMounted(load)
  return { rows, state, load }
}

const { rows: sessions, state: lessonState, load: loadLessons } = useDashboardList(api.sessions)
const { rows: pdfs, state: pdfState, load: loadPdfs } = useDashboardList(api.pdfs)
const statuses = ['draft', 'capturing', 'processing', 'finalized']
const counts = computed(() => {
  const result = Object.fromEntries(statuses.map(status => [status, 0]))
  for (const lesson of sessions.value) {
    if (statuses.includes(lesson.status)) result[lesson.status]++
  }
  return result
})
const pdfBase = API_BASE.replace(/\/+$/, '') + '/pdfs/'
function formatDate(value) {
  const date = new Date(value.length === 10 ? value + 'T00:00:00' : value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })
}
function refresh() {
  loadLessons()
  loadPdfs()
}
</script>

<template>
  <div class="professor-home">
    <header class="heading">
      <div><h1>Professor Dashboard</h1><p>Manage your lessons and teaching materials.</p></div>
      <button :disabled="lessonState === 'loading' || pdfState === 'loading'" @click="refresh">Refresh</button>
    </header>

    <section class="capture">
      <div><ScanLine aria-hidden="true" /><h2>Capture &amp; Review</h2>
        <p>Capture the whiteboard, review the text extracted by Gemini OCR, then generate your lesson PDF.</p>
      </div>
      <RouterLink to="/capture">Open Capture Workspace <ArrowRight aria-hidden="true" /></RouterLink>
    </section>

    <section class="panel">
      <h2>Session status</h2>
      <p v-if="lessonState === 'loading'" role="status">Loading listed sessions…</p>
      <p v-else-if="lessonState === 'error'">Session counts are unavailable.</p>
      <template v-else>
        <p>Counts for listed sessions.</p>
        <dl><div v-for="status in statuses" :key="status"><dt>{{ status }}</dt><dd>{{ counts[status] }}</dd></div></dl>
      </template>
    </section>

    <section class="panel">
      <div class="heading"><h2>My Recent Lessons</h2><RouterLink to="/sessions">View All</RouterLink></div>
      <p v-if="lessonState === 'loading'" role="status">Loading lessons…</p>
      <p v-else-if="lessonState === 'error'" role="alert">Lessons are unavailable. <button @click="loadLessons">Retry</button></p>
      <p v-else-if="!sessions.length">No lesson sessions yet.</p>
      <ul v-else>
        <li v-for="lesson in sessions.slice(0, 5)" :key="lesson.id">
          <div><RouterLink :to="'/sessions/' + lesson.id">{{ lesson.title || 'Untitled lesson' }}</RouterLink>
            <p>{{ [lesson.course_code, lesson.course_name, lesson.date && formatDate(lesson.date)].filter(Boolean).join(' · ') }}</p>
          </div>
          <div class="meta"><span class="state">{{ lesson.status }}</span>
            <span v-if="lesson.pdf_count != null">{{ lesson.pdf_count }} {{ lesson.pdf_count === 1 ? 'PDF' : 'PDFs' }}</span>
          </div>
        </li>
      </ul>
    </section>

    <section class="panel">
      <div class="heading"><h2>Recent PDF materials</h2><RouterLink to="/archive"><FileText /> PDF Archive</RouterLink></div>
      <p v-if="pdfState === 'loading'" role="status">Loading materials…</p>
      <p v-else-if="pdfState === 'error'" role="alert">Materials are unavailable. <button @click="loadPdfs">Retry</button></p>
      <p v-else-if="!pdfs.length">No PDF materials yet.</p>
      <ul v-else>
        <li v-for="pdf in pdfs.slice(0, 5)" :key="pdf.id">
          <div><a :href="pdfBase + pdf.id + '/download/'" target="_blank" rel="noopener">{{ pdf.session_title || 'View lesson PDF' }}</a>
            <p>{{ [pdf.course_name, pdf.created_at && formatDate(pdf.created_at)].filter(Boolean).join(' · ') }}</p>
          </div>
          <a :href="pdfBase + pdf.id + '/download/?download=1'" download :aria-label="'Download PDF: ' + (pdf.session_title || 'lesson')">Download</a>
        </li>
      </ul>
    </section>
    <nav aria-label="Course management"><RouterLink to="/courses"><BookOpen /> Course Catalog</RouterLink></nav>
  </div>
</template>

<style scoped>
.professor-home { display: grid; gap: 20px; color: #11253f; font-size: .9375rem; overflow-wrap: anywhere; }
h1, h2, p, dl, dd, ul { margin: 0; }
h1 { font-size: 1.75rem; line-height: 1.25; }
h2 { font-size: 1.125rem; }
p, .meta { color: #50637a; }
p { margin-top: .4rem; }
.panel, .capture { padding: 20px; border-radius: 12px; }
.panel { background: white; border: 1px solid #d9e2ec; }
.heading, .capture, li, .meta { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.heading, .capture, li { justify-content: space-between; }
.capture { background: #11253f; color: white; padding: clamp(20px, 3vw, 32px); }
.capture div { max-width: 32rem; }
.capture h2 { font-size: 1.4rem; margin-top: .5rem; color: white; }
.capture p { color: #d8e6f4; }
a { color: #305982; font-weight: 600; }
.capture a, button { border-radius: 6px; background: white; padding: .55rem .85rem; }
.capture a, nav a, .heading a { display: inline-flex; align-items: center; gap: 8px; }
a svg { width: 17px; height: 17px; }
button { color: #305982; border: 1px solid #adbdcd; font: inherit; cursor: pointer; }
button:disabled { opacity: .6; cursor: wait; }
dl { display: grid; grid-template-columns: repeat(4,minmax(0,1fr)); gap: 12px; margin-top: 14px; }
dl div { background: #f3f6fa; border-radius: 8px; padding: .65rem .85rem; }
dt, .state { text-transform: capitalize; }
dd { font-size: 1.25rem; font-weight: 650; }
ul { list-style: none; padding: 0; margin-top: 12px; }
li { border-top: 1px solid #e2e8f0; padding: 12px 0; }
li:last-child { padding-bottom: 0; }
.state { background: #eaf1f8; color: #305982; border-radius: 16px; padding: .2rem .6rem; }
.professor-home :focus-visible { outline: 3px solid #518cc4; outline-offset: 3px; }
@media (max-width: 600px) {
  .professor-home { gap: 16px; }
  .panel { padding: 16px; }
  dl { grid-template-columns: repeat(2,minmax(0,1fr)); }
  li { flex-direction: column; align-items: flex-start; }
}
</style>
