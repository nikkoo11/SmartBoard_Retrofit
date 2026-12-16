<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { BookOpen, Check, Copy, ExternalLink, FileText, Send } from 'lucide-vue-next'
import 'katex/dist/katex.min.css'
import { api, API_BASE } from '../services/api.js'
import { renderMarkdown } from '../utils/renderMarkdown.js'

const questionLimit = __ASSISTANT_QUESTION_CHARS__
const actions = [
  { label: 'Summarize Lesson', prompt: 'Summarize the main points of this lesson in a short list.' },
  { label: 'Explain Simply', prompt: 'Explain the key concepts of this lesson in simple terms.' },
  { label: 'Generate Quiz', prompt: 'Create practice questions based on this lesson. Put the questions first, followed by a clearly separated answer key.' },
  { label: 'Create Reviewer', prompt: 'Create a study reviewer for this lesson with key terms, important concepts, and points to revisit.' },
]

const materials = ref([])
const listState = ref('loading')
const listError = ref('')
const selectedId = ref(null)
const selected = computed(() => materials.value.find(pdf => pdf.id === selectedId.value))
const draft = ref('')
const questionLength = computed(() => Array.from(draft.value.trim()).length)
const turns = ref([])
const pending = ref('')
const error = ref('')
const questionBox = ref(null)
const copiedIndex = ref(null)
const copyErrorIndex = ref(null)
let activeRequest
let copyTimer

async function copyAnswer(text, index) {
  clearTimeout(copyTimer)
  copiedIndex.value = null
  copyErrorIndex.value = null
  try {
    if (!navigator?.clipboard?.writeText) {
      throw new Error('Clipboard unavailable')
    }
    await navigator.clipboard.writeText(String(text ?? ''))
    copiedIndex.value = index
  } catch {
    copyErrorIndex.value = index
  }
  copyTimer = setTimeout(() => {
    copiedIndex.value = null
    copyErrorIndex.value = null
  }, 2000)
}

function pdfLink(pdf) {
  // Resolve only the protected document path against the configured API origin.
  return API_BASE.replace(/\/+$/, '') + '/pdfs/' + pdf.id + '/download/'
}

async function loadMaterials() {
  listState.value = 'loading'
  listError.value = ''
  try {
    const docs = []
    let page = 1
    let more
    do {
      const data = await api.pdfs(page === 1 ? '' : '?page=' + page)
      const rows = Array.isArray(data) ? data : data.results
      if (!Array.isArray(rows)) throw new Error('Invalid materials list')
      docs.push(...rows)
      more = Boolean(data.next)
      page++
    } while (more)
    materials.value = docs
    listState.value = 'ready'
  } catch (err) {
    listState.value = 'error'
    listError.value = [401, 403].includes(err.status)
      ? 'Learning materials require an active student session.'
      : 'Learning materials could not be loaded.'
  }
}

function cancelQuestion() {
  activeRequest?.abort()
  activeRequest = undefined
  pending.value = ''
}

watch(selectedId, () => {
  cancelQuestion()
  turns.value = []
  draft.value = ''
  error.value = ''
}, { flush: 'sync' })

function failureMessage(err) {
  if (err.name === 'TimeoutError' || err.status === 504) return 'The request timed out. Try again.'
  switch (err.status) {
    case 401: case 403: return 'Access denied. Check that you are signed in as a student.'
    case 400: return 'The question was rejected. Check its length and wording.'
    case 404: return 'This lesson is no longer available to you. Choose another PDF.'
    case 413: return 'This PDF is too large for the study assistant.'
    case 422: return 'The assistant could not read this PDF. Choose another lesson.'
    case 429: return 'Too many questions. Wait a minute before trying again.'
    case 503: return 'The lesson file or study service is temporarily unavailable. Try again later.'
    default: return 'The assistant could not answer. Please try again.'
  }
}

async function ask(text) {
  if (!selected.value || activeRequest) return
  const question = text.trim()
  if (!question || Array.from(question).length > questionLimit) return
  const id = selectedId.value
  const controller = new AbortController()
  activeRequest = controller
  // Allow for the backend's maximum 60-second provider timeout plus transport.
  const timer = setTimeout(() => controller.abort(new DOMException('Timed out', 'TimeoutError')), 70000)
  error.value = ''
  pending.value = question
  draft.value = ''
  try {
    const result = await api.askLesson(id, question, controller.signal)
    if (activeRequest !== controller) return
    if (result?.source?.id !== id || typeof result.answer !== 'string' || !result.answer.trim()) {
      throw new Error('Invalid lesson response')
    }
    turns.value.push({ question, answer: result.answer, source: result.source })
  } catch (err) {
    if (activeRequest !== controller) return
    draft.value = question
    error.value = failureMessage(controller.signal.reason || err)
    nextTick(() => questionBox.value?.focus())
  } finally {
    clearTimeout(timer)
    if (activeRequest === controller) {
      activeRequest = undefined
      pending.value = ''
    }
  }
}

onMounted(loadMaterials)
onBeforeUnmount(() => {
  clearTimeout(copyTimer)
  cancelQuestion()
})
</script>

<template>
  <div class="study">
    <header>
      <h1>AI Study Assistant</h1>
      <p>Your personal lesson-based learning companion.</p>
    </header>

    <section class="lesson-card" aria-labelledby="lesson-heading">
      <BookOpen aria-hidden="true" />
      <h2 id="lesson-heading">Learning material</h2>
      <p v-if="listState === 'loading'" role="status">Loading your lesson PDFs…</p>
      <div v-else-if="listState === 'error'" class="line">
        <p role="alert">{{ listError }}</p>
        <button class="btn light" @click="loadMaterials">Retry</button>
      </div>
      <p v-else-if="!materials.length" role="status">No lesson PDFs are available to you yet.</p>
      <template v-else>
        <label for="study-lesson">Select a lesson PDF</label>
        <div class="line">
          <select id="study-lesson" v-model="selectedId">
            <option :value="null" disabled>Choose a lesson</option>
            <option v-for="pdf in materials" :key="pdf.id" :value="pdf.id">
              {{ [pdf.session_title || ('PDF ' + pdf.id), pdf.course_name].filter(Boolean).join(' · ') }}
            </option>
          </select>
          <a v-if="selected" class="pdf-link" :href="pdfLink(selected)" target="_blank" rel="noopener">
            Open PDF <ExternalLink aria-hidden="true" />
          </a>
        </div>
      </template>
    </section>

    <section class="panel" aria-labelledby="questions-heading">
      <h2 id="questions-heading">Study questions</h2>
      <p>Each question uses the selected PDF and is answered independently.</p>
      <div class="actions" aria-label="Quick study actions" role="group">
        <button v-for="action in actions" :key="action.label" class="btn light" type="button"
          :disabled="!selected || !!pending || Array.from(action.prompt).length > questionLimit"
          @click="ask(action.prompt)">{{ action.label }}</button>
      </div>

      <div role="log" aria-label="Lesson questions and answers" aria-live="polite">
        <article v-for="(turn, index) in turns" :key="index">
          <h3>Your question</h3><p class="message">{{ turn.question }}</p>
          <div class="answer-header">
            <h3>Assistant</h3>
            <button type="button" class="copy-btn" @click="copyAnswer(turn.answer, index)"
              :aria-label="copiedIndex === index ? 'Copied answer' : 'Copy answer'">
              <Check v-if="copiedIndex === index" aria-hidden="true" />
              <Copy v-else aria-hidden="true" />
              <span>{{ copiedIndex === index ? 'Copied' : (copyErrorIndex === index ? 'Copy failed' : 'Copy answer') }}</span>
            </button>
          </div>
          <div class="assistant-markdown" v-html="renderMarkdown(turn.answer)" />
          <a class="source" :href="pdfLink(turn.source)" target="_blank" rel="noopener">
            <FileText aria-hidden="true" />
            Source · {{ [turn.source.session_title || ('PDF ' + turn.source.id), turn.source.course_name].filter(Boolean).join(' · ') }}
          </a>
        </article>
        <div v-if="pending" class="waiting">
          <h3>Your question</h3><p class="message">{{ pending }}</p><p>Reading your lesson…</p>
        </div>
      </div>

      <form @submit.prevent="ask(draft)">
        <label for="study-question">Your question</label>
        <textarea id="study-question" ref="questionBox" v-model="draft" rows="3"
          :disabled="!selected || !!pending" placeholder="What would you like to understand?"
          :aria-invalid="questionLength > questionLimit" aria-describedby="question-count" />
        <div class="compose-line">
          <span id="question-count">{{ questionLength }} / {{ questionLimit }} characters</span>
          <button class="btn submit" :disabled="!selected || !!pending || !questionLength || questionLength > questionLimit">
            <Send aria-hidden="true" /> Ask question
          </button>
        </div>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
      </form>
      <p class="accuracy">AI answers can contain mistakes. Check important details against the lesson PDF.</p>
    </section>
  </div>
</template>

<style scoped>
.study { display: grid; gap: 20px; color: #11253f; overflow-wrap: anywhere; }
h1, h2, h3, p { margin: 0; }
h1 { font-size: 1.75rem; line-height: 1.25; }
h2 { font-size: 1.2rem; }
h3, label { font-size: .875rem; font-weight: 650; }
p, #question-count { color: #50637a; }
p { margin-top: .35rem; }
.lesson-card, .panel { min-width: 0; border-radius: 12px; padding: clamp(18px, 3vw, 30px); }
.lesson-card { background: #11253f; color: white; }
.lesson-card h2 { color: white; margin: .45rem 0 .7rem; }
.lesson-card p { color: #dae6f3; }
label { display: block; margin-bottom: .4rem; }
.line, .actions, .compose-line { display: flex; align-items: center; gap: .7rem; flex-wrap: wrap; }
select { flex: 1 1 16rem; min-width: 0; background: white; color: #11253f; }
select, .btn { min-height: 44px; }
.pdf-link, .source { display: inline-flex; align-items: center; gap: .5rem; min-height: 44px; font-weight: 600; }
.pdf-link { color: white; text-decoration: underline; }
.source { color: #305982; }
a svg, .btn svg { width: 16px; height: 16px; flex-shrink: 0; }
.panel { background: white; border: 1px solid #d9e2ec; }
.actions { margin: 1rem 0; }
.light { color: #234767; background: #f2f6fa; border: 1px solid #b8c8d8; }
.light:hover:enabled { background: #e3edf6; }
article, .waiting { background: #f3f6fa; border-radius: 8px; padding: 1rem; margin: .8rem 0; }
.message { white-space: pre-wrap; color: #192e48; margin: .3rem 0 .8rem; }
.answer-header { display: flex; align-items: center; justify-content: space-between; gap: .75rem; flex-wrap: wrap; }
.copy-btn {
  display: inline-flex; align-items: center; gap: .4rem;
  min-height: 36px; padding: .25rem .65rem; border-radius: 6px;
  font-size: .8125rem; font-weight: 600; color: #234767;
  background: #ffffff; border: 1px solid #b8c8d8; cursor: pointer;
}
.copy-btn:hover { background: #e3edf6; }
.copy-btn svg { width: 14px; height: 14px; flex-shrink: 0; }
.assistant-markdown { color: #192e48; line-height: 1.65; font-size: .96875rem; margin: .45rem 0 .85rem; overflow-wrap: break-word; }
.assistant-markdown :deep(> :first-child) { margin-top: 0; }
.assistant-markdown :deep(> :last-child) { margin-bottom: 0; }
.assistant-markdown :deep(h1),
.assistant-markdown :deep(h2),
.assistant-markdown :deep(h3),
.assistant-markdown :deep(h4) { color: #11253f; font-weight: 700; line-height: 1.3; margin: 1.05rem 0 .45rem; }
.assistant-markdown :deep(h1) { font-size: 1.25rem; }
.assistant-markdown :deep(h2) { font-size: 1.125rem; border-bottom: 1px solid #d9e2ec; padding-bottom: .25rem; }
.assistant-markdown :deep(h3) { font-size: 1rem; }
.assistant-markdown :deep(h4) { font-size: .95rem; }
.assistant-markdown :deep(p) { color: #192e48; margin: .6rem 0; }
.assistant-markdown :deep(ul),
.assistant-markdown :deep(ol) { margin: .55rem 0 .75rem; padding-left: 1.4rem; }
.assistant-markdown :deep(ul) { list-style-type: disc; }
.assistant-markdown :deep(ol) { list-style-type: decimal; }
.assistant-markdown :deep(li) { margin: .3rem 0; }
.assistant-markdown :deep(blockquote) { border-left: 3px solid #518cc4; padding-left: .85rem; margin: .7rem 0; color: #305982; }
.assistant-markdown :deep(code) { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: .875em; background: #e6eef6; color: #11253f; padding: .12rem .35rem; border-radius: 4px; }
.assistant-markdown :deep(pre) { background: #11253f; color: #f2f6fa; padding: .85rem 1rem; border-radius: 8px; overflow-x: auto; margin: .75rem 0; line-height: 1.5; }
.assistant-markdown :deep(pre code) { background: transparent; color: inherit; padding: 0; font-size: .85rem; }
.assistant-markdown :deep(.table-scroll) { overflow-x: auto; max-width: 100%; margin: .75rem 0; border: 1px solid #d9e2ec; border-radius: 8px; background: #ffffff; }
.assistant-markdown :deep(table) { width: 100%; border-collapse: collapse; font-size: .9rem; text-align: left; }
.assistant-markdown :deep(th),
.assistant-markdown :deep(td) { padding: .5rem .75rem; border-bottom: 1px solid #d9e2ec; vertical-align: top; }
.assistant-markdown :deep(th) { background: #e8eff6; color: #11253f; font-weight: 700; }
.assistant-markdown :deep(tr:last-child td) { border-bottom: 0; }
.assistant-markdown :deep(.katex-display) { overflow-x: auto; overflow-y: hidden; max-width: 100%; padding: .35rem 0; margin: .65rem 0; }
.assistant-markdown :deep(.plain-fallback) { white-space: pre-wrap; margin: 0; }
.assistant-markdown :deep(a) { color: #1d4ed8; text-decoration: underline; }
form { border-top: 1px solid #d9e2ec; padding-top: 1rem; }
textarea { width: 100%; resize: vertical; min-height: 5rem; }
.compose-line { justify-content: space-between; margin-top: .5rem; }
#question-count, .accuracy { font-size: .8125rem; }
.submit { background: #11253f; color: white; }
.error { color: #8c2b27; }
.accuracy { margin-top: 1rem; }
.study :focus-visible { outline: 3px solid #518cc4; outline-offset: 3px; }
@media (max-width: 600px) {
  .study { gap: 16px; }
  .actions { display: grid; grid-template-columns: 1fr 1fr; }
  .actions button { white-space: normal; }
}
</style>
