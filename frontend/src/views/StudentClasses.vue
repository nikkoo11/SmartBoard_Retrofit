<script setup>
import { onMounted, ref } from 'vue'
import { ArrowRight, BookOpen } from 'lucide-vue-next'
import { api } from '../services/api.js'

const classes = ref([])
const state = ref('loading')
const code = ref('')
const submitting = ref(false)
const feedback = ref('')
const error = ref('')

async function load() {
  state.value = 'loading'
  try {
    const profile = await api.me()
    if (profile.role !== 'student' || !Array.isArray(profile.enrollments)) throw new Error()
    classes.value = profile.enrollments
    state.value = 'ready'
  } catch {
    state.value = 'error'
  }
}

async function join() {
  const value = code.value.trim()
  if (!value || submitting.value || state.value !== 'ready') return
  submitting.value = true
  feedback.value = ''
  error.value = ''
  try {
    const result = await api.joinSection({ code: value })
    feedback.value = result.detail
    code.value = ''
    await load()
  } catch (err) {
    error.value = err.status === 400 ? 'This code is invalid, expired, inactive, or fully used.'
      : 'Could not join the class. Check your connection and try again.'
  } finally {
    submitting.value = false
  }
}
onMounted(load)
</script>

<template>
  <section class="classes">
    <h1>My Classes</h1>
    <form @submit.prevent="join">
      <label for="join-class">Enrollment code</label>
      <div class="controls">
        <input id="join-class" v-model="code" required autocomplete="off" :disabled="submitting" />
        <button class="btn" :disabled="submitting || state !== 'ready' || !code.trim()">
          {{ submitting ? 'Joining…' : 'Join Class' }}
        </button>
      </div>
      <p v-if="feedback" role="status">{{ feedback }}</p>
      <p v-if="error" role="alert">{{ error }}</p>
    </form>
    <p v-if="state === 'loading'" role="status">Loading classes…</p>
    <div v-else-if="state === 'error'" role="alert">Your classes could not be loaded.
      <button class="btn" @click="load">Retry</button>
    </div>
    <p v-else-if="!classes.length">No classes yet. Use the enrollment code from your professor to join.</p>
    <ul v-else>
      <li v-for="course in classes" :key="course.id">
        <span class="subject"><BookOpen :size="18" aria-hidden="true" /> {{ course.code }}</span>
        <h2>{{ course.name }}</h2>
        <dl>
          <template v-if="course.year_level"><dt>Year level</dt><dd>{{ course.year_level }}</dd></template>
          <template v-if="course.section"><dt>Section</dt><dd>{{ course.section }}</dd></template>
          <template v-if="course.assigned_professor"><dt>Professor</dt><dd>{{ course.assigned_professor.username }}</dd></template>
        </dl>
        <RouterLink :to="{ path: '/archive', query: { course_id: course.id } }">View Learning Materials <ArrowRight :size="16" aria-hidden="true" /></RouterLink>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.classes { display: grid; gap: 1.25rem; color: #11253f; overflow-wrap: anywhere; }
h1, h2, ul, dl, dd, p { margin: 0; }
h1 { font-size: 1.75rem; }
h2 { font-size: 1.2rem; margin-top: .6rem; }
form, li { padding: clamp(1rem, 3vw, 1.5rem); border-radius: 12px; }
form { background: #11253f; color: white; }
label { font-weight: 600; }
.controls, .subject, a { display: flex; align-items: center; gap: .6rem; }
.controls { flex-wrap: wrap; margin-top: .5rem; }
input { background: white; color: #11253f; width: min(100%, 20rem); min-width: 0; min-height: 44px; }
.btn { min-height: 44px; background: #f3f6fa; color: #11253f; }
.btn:disabled { opacity: .65; }
form p { margin-top: .65rem; }
ul { list-style: none; padding: 0; display: grid; gap: 1rem; grid-template-columns: repeat(auto-fit, minmax(min(100%, 17rem), 1fr)); }
li { background: white; border: 1px solid #d9e2ec; display: flex; flex-direction: column; }
.subject, a { color: #305982; font-weight: 600; }
dl { display: grid; grid-template-columns: auto 1fr; gap: .35rem 1rem; margin: 1rem 0; }
dt { color: #50637a; }
a { margin-top: auto; min-height: 44px; }
</style>
