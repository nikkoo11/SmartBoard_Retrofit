<script setup>
import { computed, onMounted, ref } from 'vue'
import { api } from '../services/api.js'

const classes = ref([])
const loading = ref(true)
const busy = ref(false)
const error = ref('')
const notice = ref('')
const students = ref([])
const rosterId = ref(null)
const editing = ref(null)
const maxUses = ref(30)
const expiry = ref('')
const studentCount = computed(() => classes.value.reduce((sum, c) => sum + c.student_count, 0))

async function load() {
  loading.value = true
  classes.value = []
  rosterId.value = editing.value = null
  error.value = notice.value = ''
  try { classes.value = await api.myClasses() }
  catch { error.value = 'Your assigned classes could not be loaded.' }
  finally { loading.value = false }
}

function beginCode(c) {
  error.value = notice.value = ''
  editing.value = c.id
  maxUses.value = c.enrollment_code?.max_uses ?? 30
  const date = c.enrollment_code?.expires_at && new Date(c.enrollment_code.expires_at)
  expiry.value = date ? new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16) : ''
}

async function action(work) {
  if (busy.value) return
  busy.value = true
  error.value = notice.value = ''
  try { await work() }
  catch (err) {
    if ([403, 404, 409].includes(err.status)) await load()
    error.value = err.message || 'Request failed. Please try again.'
  } finally { busy.value = false }
}

function saveCode(c) {
  if (expiry.value && new Date(expiry.value) <= new Date()) {
    error.value = 'Choose a future expiration.'
    return
  }
  action(async () => {
    c.enrollment_code = await api.changeClassCode(c.id, {
      previous_id: c.enrollment_code?.id ?? null, max_uses: maxUses.value,
      expires_at: expiry.value ? new Date(expiry.value).toISOString() : null,
    })
    editing.value = null
    notice.value = 'Enrollment code saved.'
  })
}

function viewStudents(c) {
  if (rosterId.value === c.id) { rosterId.value = null; return }
  rosterId.value = null
  action(async () => {
    students.value = await api.classStudents(c.id)
    rosterId.value = c.id
  })
}

async function copy(code) {
  try { await navigator.clipboard.writeText(code); notice.value = 'Code copied.' }
  catch { notice.value = 'Select the displayed code and copy it manually.' }
}

onMounted(load)
</script>

<template>
  <div class="classes">
    <header><div><h1>My Classes</h1><p>Manage enrollment for your assigned sections.</p></div>
      <button class="btn btn-secondary" :disabled="loading || busy" @click="load">Refresh</button>
    </header>
    <p v-if="loading" role="status">Loading assigned classes…</p>
    <div v-if="error" class="alert alert-error" role="alert">{{ error }}
      <button class="btn btn-secondary" :disabled="busy" @click="load">Retry</button>
    </div>
    <p v-if="notice" role="status">{{ notice }}</p>
    <template v-if="!loading && (classes.length || !error)">
      <dl class="summary">
        <div><dt>Assigned classes</dt><dd>{{ classes.length }}</dd></div>
        <div><dt>Enrolled students</dt><dd>{{ studentCount }}</dd></div>
      </dl>
      <p v-if="!classes.length" class="panel">You have no assigned classes.</p>
      <section v-for="c in classes" :key="c.id" class="panel">
        <header><div><h2>{{ c.name }}</h2><p>{{ [c.code, c.year_level, c.section].filter(Boolean).join(' · ') }}</p></div>
          <button class="btn btn-secondary" :disabled="busy" :aria-expanded="rosterId === c.id" @click="viewStudents(c)">
            {{ rosterId === c.id ? 'Hide Students' : 'View Students' }} ({{ c.student_count }})
          </button>
        </header>
        <div class="code-box">
          <h3>Enrollment code</h3>
          <template v-if="c.enrollment_code">
            <code>{{ c.enrollment_code.value }}</code>
            <p>{{ c.enrollment_code.valid ? 'Available' : 'Expired or fully used' }} ·
              {{ c.enrollment_code.use_count }} of {{ c.enrollment_code.max_uses }} uses<span v-if="c.enrollment_code.expires_at">
              · Expires {{ new Date(c.enrollment_code.expires_at).toLocaleString() }}</span></p>
          </template>
          <p v-else>No active enrollment code.</p>
          <div class="actions">
            <button v-if="c.enrollment_code" class="btn btn-secondary" @click="copy(c.enrollment_code.value)">Copy Code</button>
            <button class="btn btn-primary" :disabled="busy" @click="beginCode(c)">{{ c.enrollment_code ? 'Regenerate Code' : 'Generate Code' }}</button>
          </div>
          <form v-if="editing === c.id" @submit.prevent="saveCode(c)">
            <p v-if="c.enrollment_code">Regenerating invalidates all previous active codes for this class. Existing students stay enrolled.</p>
            <label>Maximum uses<input type="number" v-model.number="maxUses" min="1" max="2147483647" required /></label>
            <label>Expiration (optional)<input type="datetime-local" v-model="expiry" /></label>
            <div class="actions">
              <button class="btn btn-primary" :disabled="busy">{{ c.enrollment_code ? 'Confirm regeneration' : 'Create code' }}</button>
              <button type="button" class="btn btn-secondary" :disabled="busy" @click="editing = null">Cancel</button>
            </div>
          </form>
        </div>
        <div v-if="rosterId === c.id" class="roster">
          <h3>Enrolled students</h3>
          <p v-if="!students.length">No students enrolled yet.</p>
          <ul v-else><li v-for="s in students" :key="s.username">{{ s.username }} <span v-if="s.student_id">· {{ s.student_id }}</span></li></ul>
        </div>
      </section>
    </template>
  </div>
</template>

<style scoped>
.classes { display: grid; gap: 18px; color: #11253f; overflow-wrap: anywhere; }
h1, h2, h3, p, dl, dd { margin: 0; }
h1 { font-size: 1.75rem; } h2 { font-size: 1.2rem; } h3 { font-size: 1rem; }
p { margin-top: .35rem; color: #50637a; }
header, .summary, .actions { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
header { justify-content: space-between; }
.summary, .panel { border-radius: 12px; padding: clamp(18px, 3vw, 30px); }
.summary { background: #11253f; color: white; gap: 2rem; }
dt { color: #d8e6f4; } dd { font-size: 1.6rem; font-weight: 650; }
.panel { background: white; border: 1px solid #d9e2ec; min-width: 0; }
.code-box { background: #f3f6fa; padding: 16px; border-radius: 8px; margin-top: 1rem; }
code { display: block; margin-top: .5rem; user-select: all; }
.actions, .roster { margin-top: .8rem; }
button { min-height: 42px; }
form { border-top: 1px solid #cbd6e3; padding-top: .7rem; margin-top: .9rem; }
label { display: block; margin-top: .6rem; max-width: 22rem; }
input { display: block; min-width: 0; }
.classes :focus-visible { outline: 3px solid #518cc4; outline-offset: 3px; }
</style>
