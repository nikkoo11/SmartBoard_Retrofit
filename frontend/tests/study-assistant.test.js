import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'
import { compileScript, parse } from '@vue/compiler-sfc'
import { computed, nextTick, ref, watch } from 'vue'

const source = readFileSync(new URL('../src/views/AiAssistant.vue', import.meta.url), 'utf8')
const script = compileScript(parse(source).descriptor, { id: 'study-test' }).content
const lesson = { id: 5, session_title: 'Light', course_name: 'Physics' }
const second = { id: 8, session_title: 'Sound', course_name: 'Physics' }
const reply = pdf => ({ answer: 'An answer', source: pdf })

async function setup(api) {
  const context = vm.createContext({ AbortController, DOMException, setTimeout, clearTimeout, navigator: { clipboard: { writeText: async () => {} } }, __ASSISTANT_QUESTION_CHARS__: 1500 })
  const noop = () => {}
  const imports = {
    vue: { computed, nextTick, ref, watch, onMounted: noop, onBeforeUnmount: noop },
    '../services/api.js': { api, API_BASE: '/api' },
    '../utils/renderMarkdown.js': { renderMarkdown: text => String(text ?? '') },
    'katex/dist/katex.min.css': {},
    'lucide-vue-next': { BookOpen: {}, Check: {}, Copy: {}, ExternalLink: {}, FileText: {}, Send: {} },
  }
  const module = new vm.SourceTextModule(script, { context })
  await module.link(name => new vm.SyntheticModule(Object.keys(imports[name]), function () {
    for (const [key, value] of Object.entries(imports[name])) this.setExport(key, value)
  }, { context }))
  await module.evaluate()
  return module.namespace.default.setup({}, { expose: noop })
}

test('lessons handle load failure, empty list, and authorized pagination', async () => {
  const api = { pdfs: async () => { throw Error() } }
  const page = await setup(api)
  assert.equal(page.listState.value, 'loading')
  await page.loadMaterials()
  assert.equal(page.listState.value, 'error')
  api.pdfs = async () => []
  await page.loadMaterials()
  assert.equal(page.listState.value, 'ready')
  assert.equal(page.materials.value.length, 0)
  api.pdfs = async query => query === '' ? { results: [lesson], next: '?page=2' } : { results: [second], next: null }
  await page.loadMaterials()
  assert.equal(page.materials.value.length, 2)
  assert.equal(page.selected.value, undefined)
})

test('all four quick actions use the selected lesson and an independent question', async () => {
  const calls = []
  const page = await setup({ askLesson: async (id, prompt) => { calls.push([id, prompt]); return reply(lesson) } })
  await page.ask('No lesson')
  page.materials.value = [lesson]
  page.selectedId.value = lesson.id
  await page.ask('  ')
  await page.ask('x'.repeat(1501))
  assert.equal(calls.length, 0)
  for (const action of page.actions) await page.ask(action.prompt)
  assert.equal(calls.length, 4)
  assert.match(calls[2][1], /questions.*separated answer key/i)
  for (const [i, [id, prompt]] of calls.entries()) {
    assert.equal(id, lesson.id)
    assert.equal(page.turns.value[i].question, prompt)
    assert.equal(page.turns.value[i].answer, 'An answer')
    assert.equal(page.pdfLink(page.turns.value[i].source), '/api/pdfs/5/download/')
  }
})

test('pending question cannot be duplicated or restored by a late response after switching away and back', async () => {
  let resolve, calls = 0
  const page = await setup({ askLesson: () => { calls++; return new Promise(done => { resolve = done }) } })
  page.materials.value = [lesson, second]
  page.selectedId.value = lesson.id
  const first = page.ask('Explain')
  await page.ask('Duplicate')
  assert.equal(calls, 1)
  page.selectedId.value = second.id
  page.selectedId.value = lesson.id
  resolve(reply(lesson))
  await first
  assert.equal(page.turns.value.length, 0)
  assert.equal(page.pending.value, '')
})

test('failed questions are recoverable and a retry receives its source', async () => {
  let status = 429
  const page = await setup({ askLesson: async () => {
    if (status) throw Object.assign(Error(), { status })
    return reply(lesson)
  } })
  page.materials.value = [lesson]
  page.selectedId.value = lesson.id
  for (const [code, message] of [[429, /minute/], [504, /timed out/], [403, /Access denied/], [404, /no longer/],
    [413, /too large/], [422, /read this PDF/], [503, /temporarily/], [502, /try again/], [400, /rejected/]]) {
    status = code
    await page.ask('Help me')
    assert.match(page.error.value, message)
    assert.equal(page.draft.value, 'Help me')
  }
  status = 0
  await page.ask(page.draft.value)
  assert.equal(page.error.value, '')
  assert.equal(page.turns.value.length, 1)
})

test('copyAnswer copies raw answer text and reports clipboard failure', async () => {
  let copied = ''
  const context = vm.createContext({
    AbortController, DOMException, setTimeout, clearTimeout,
    navigator: { clipboard: { writeText: async text => { copied = text } } },
    __ASSISTANT_QUESTION_CHARS__: 1500,
  })
  const noop = () => {}
  const imports = {
    vue: { computed, nextTick, ref, watch, onMounted: noop, onBeforeUnmount: noop },
    '../services/api.js': { api: {}, API_BASE: '/api' },
    '../utils/renderMarkdown.js': { renderMarkdown: text => String(text ?? '') },
    'katex/dist/katex.min.css': {},
    'lucide-vue-next': { BookOpen: {}, Check: {}, Copy: {}, ExternalLink: {}, FileText: {}, Send: {} },
  }
  const module = new vm.SourceTextModule(script, { context })
  await module.link(name => new vm.SyntheticModule(Object.keys(imports[name]), function () {
    for (const [key, value] of Object.entries(imports[name])) this.setExport(key, value)
  }, { context }))
  await module.evaluate()
  const page = module.namespace.default.setup({}, { expose: noop })
  await page.copyAnswer('**Bold** $x^2$', 0)
  assert.equal(copied, '**Bold** $x^2$')
  assert.equal(page.copiedIndex.value, 0)
  assert.equal(page.copyErrorIndex.value, null)

  context.navigator.clipboard.writeText = async () => { throw new Error('denied') }
  await page.copyAnswer('fail', 1)
  assert.equal(page.copyErrorIndex.value, 1)
  assert.equal(page.copiedIndex.value, null)
})
