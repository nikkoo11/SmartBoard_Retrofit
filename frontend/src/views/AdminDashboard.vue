<script setup>
import { onMounted, ref } from 'vue'
import { ArrowUpRight, BookOpen, CalendarDays, FileText, Settings } from 'lucide-vue-next'
import { api } from '../services/api.js'

const management = [
  { label: 'Courses & Sections', to: '/courses', icon: BookOpen },
  { label: 'Lesson Sessions', to: '/sessions', icon: CalendarDays },
  { label: 'PDF Records', to: '/archive', icon: FileText },
  { label: 'System Settings', to: '/settings', icon: Settings },
]

const approvals = ref([])
const pendingCount = ref(null)
const approvalState = ref('loading')
const sessions = ref([])
const sessionState = ref('loading')
const busy = ref(new Set())
const actionError = ref('')
const actionNotice = ref('')

async function loadApprovals() {
  approvalState.value = 'loading'
  try {
    const data = await api.teacherApprovals()
    const rows = Array.isArray(data) ? data : data.results
    if (!Array.isArray(rows)) throw new Error('Invalid approval list')
    approvals.value = rows
    pendingCount.value = Array.isArray(data) ? rows.length : data.count
    approvalState.value = 'ready'
  } catch {
    approvalState.value = 'error'
  }
}

async function loadSessions() {
  sessionState.value = 'loading'
  try {
    const data = await api.sessions()
    const rows = Array.isArray(data) ? data : data.results
    sessions.value = rows.slice(0, 5)
    sessionState.value = 'ready'
  } catch {
    sessionState.value = 'error'
  }
}

async function decide(applicant, approve) {
  if (busy.value.has(applicant.id)) return
  const verb = approve ? 'Approve' : 'Reject'
  const name = applicant.full_name || applicant.username
  if (!window.confirm(verb + ' the professor registration for ' + name + '?')) return
  busy.value.add(applicant.id)
  actionError.value = actionNotice.value = ''
  try {
    if (approve) await api.approveTeacher(applicant.id)
    else await api.rejectTeacher(applicant.id)
    actionNotice.value = name + (approve ? ' was approved.' : ' was rejected.')
    await loadApprovals()
  } catch (err) {
    actionError.value = err.message || 'Could not update the application. Please retry.'
  } finally {
    busy.value.delete(applicant.id)
  }
}

function formatDate(value) {
  const date = new Date(value.length === 10 ? value + 'T00:00:00' : value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })
}

onMounted(() => {
  loadApprovals()
  loadSessions()
})
</script>

<template>
  <div class="admin-home">
    <header>
      <h1>Admin Dashboard</h1>
      <p>Manage your academic workspace.</p>
    </header>

    <section class="panel">
      <div class="section-head">
        <h2>Pending professor approvals <span v-if="approvalState === 'ready' && pendingCount != null" class="count">{{ pendingCount }}</span></h2>
        <RouterLink to="/admin/teacher-approvals" aria-label="View all professor approvals">View All</RouterLink>
      </div>
      <p v-if="approvalState === 'loading'" role="status">Loading applications…</p>
      <p v-else-if="approvalState === 'error'" role="alert">Applications are unavailable. <button @click="loadApprovals">Retry</button></p>
      <p v-else-if="!approvals.length">No applications awaiting review.</p>
      <ul v-else>
        <li v-for="person in approvals" :key="person.id">
          <div><strong>{{ person.full_name || person.username }}</strong>
            <p>{{ person.email }}<span v-if="person.created_at"> · Registered {{ formatDate(person.created_at) }}</span></p>
          </div>
          <div class="actions">
            <button class="approve" :disabled="busy.has(person.id)" @click="decide(person, true)">Approve</button>
            <button :disabled="busy.has(person.id)" @click="decide(person, false)">Reject</button>
          </div>
        </li>
      </ul>
      <p v-if="actionNotice" role="status">{{ actionNotice }}</p>
      <p v-if="actionError" role="alert">{{ actionError }}</p>
    </section>

    <section>
      <h2>Academic management</h2>
      <div class="management">
        <RouterLink v-for="item in management" :key="item.to" :to="item.to" class="panel shortcut">
          <component :is="item.icon" aria-hidden="true" />
          <span>{{ item.label }}</span>
          <ArrowUpRight class="arrow" aria-hidden="true" />
        </RouterLink>
      </div>
    </section>

    <section class="panel">
      <div class="section-head">
        <h2>Recent lesson sessions</h2>
        <RouterLink to="/sessions">View All Sessions</RouterLink>
      </div>
      <p v-if="sessionState === 'loading'" role="status">Loading sessions…</p>
      <p v-else-if="sessionState === 'error'" role="alert">Sessions are unavailable. <button @click="loadSessions">Retry</button></p>
      <p v-else-if="!sessions.length">No lesson sessions yet.</p>
      <ul v-else>
        <li v-for="lesson in sessions" :key="lesson.id">
          <div>
            <RouterLink :to="'/sessions/' + lesson.id">{{ lesson.title }}</RouterLink>
            <p>{{ [lesson.course_code, lesson.course_name].filter(Boolean).join(' – ') }}
              <span v-if="lesson.date"> · {{ formatDate(lesson.date) }}</span>
              <span v-if="lesson.owner_name"> · Owner: {{ lesson.owner_name }}</span>
            </p>
          </div>
          <div class="details"><span class="state">{{ lesson.status }}</span>
            <span v-if="lesson.pdf_count != null">{{ lesson.pdf_count }} {{ lesson.pdf_count === 1 ? 'PDF' : 'PDFs' }}</span>
          </div>
        </li>
      </ul>
    </section>
  </div>
</template>

<style scoped>
.admin-home { display: grid; gap: 22px; color: #11253f; font-size: .9375rem; overflow-wrap: anywhere; }
h1, h2, p, ul { margin: 0; }
h1 { font-size: 1.75rem; line-height: 1.25; }
h2 { font-size: 1.125rem; line-height: 1.35; }
p, .details { color: #50637a; }
header p, li p { margin-top: .25rem; }
.panel { background: white; border: 1px solid #d9e2ec; border-radius: 12px; padding: 20px; }
.count { display: inline-block; padding: .15rem .55rem; border-radius: 1rem; background: #eaf1f8; color: #305982; font-size: .875rem; vertical-align: middle; }
.section-head, li, .details, .actions { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.section-head, li { justify-content: space-between; }
.section-head { margin-bottom: 14px; }
a { color: #305982; font-weight: 600; }
ul { padding: 0; list-style: none; }
li { border-top: 1px solid #e2e8f0; padding: 12px 0; }
li:last-child { padding-bottom: 0; }
li > div { min-width: 0; }
button { padding: .45rem .8rem; border-radius: 6px; background: white; color: #305982; border: 1px solid #adbdcd; cursor: pointer; font: inherit; }
button.approve { background: #305982; color: white; border-color: #305982; }
button:disabled { opacity: .65; cursor: wait; }
.management { display: grid; grid-template-columns: repeat(auto-fit,minmax(min(100%, 12rem),1fr)); gap: 16px; margin-top: 12px; }
.shortcut { display: flex; align-items: center; gap: 10px; text-decoration: none; }
.shortcut:hover { background: #f8fbfe; border-color: #7896b2; }
.shortcut svg { flex: none; width: 20px; }
.shortcut .arrow { margin-left: auto; width: 15px; }
.state { text-transform: capitalize; background: #eaf1f8; color: #305982; padding: .25rem .65rem; border-radius: 20px; }
[role=alert] { color: #983328; }
.admin-home :focus-visible { outline: 2px solid #305982; outline-offset: 3px; }
@media (max-width: 600px) {
  .panel { padding: 16px; }
  .admin-home { gap: 16px; }
  li { align-items: start; flex-direction: column; }
}
</style>
