import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'
import { compileScript, parse } from '@vue/compiler-sfc'
import { computed, nextTick, ref } from 'vue'
import { useCaptureReview } from '../src/composables/useCaptureReview.js'

const filename = 'src/views/WhiteboardCapture.vue'
const source = readFileSync(new URL('../' + filename, import.meta.url), 'utf8')
const script = compileScript(parse(source, { filename }).descriptor, { id: 'capture-test' }).content
const noop = () => {}

// Exercise the compiled component's setup functions with real Vue refs and a
// simulated HTTP boundary. Lifecycle timers, navigation and devices are isolated.
async function setupPage(mode, options = {}) {
  const calls = []
  const rows = [{ id: 1, extracted_text: '', status: 'queued' }]
  const session = { id: 7, status: 'capturing', ocr_upload_trigger_enabled: mode }
  const api = {
    session: async () => ({ ...session }),
    captures: async () => ({ results: rows.slice(0, 20), next: rows.length > 20 ? '/page2' : null }),
    createCapture: async () => { calls.push('upload'); return rows[0] },
    completeCaptureCommand: async (...args) => { calls.push(['complete', ...args]) },
    cleanCapture: async () => { calls.push('clean'); return rows[0] },
    ocrCapture: async (id, query) => {
      calls.push(query)
      if (query.includes('engine=gemini')) throw new Error('Offline')
      return { text: 'Legacy result' }
    },
    updateCapture: async (id, body) => {
      calls.push(['patch', id, body.extracted_text])
      if (options.failSave) throw new Error('Could not save correction')
      const c = rows.find(row => row.id === id)
      Object.assign(c, body, { text_reviewed: true })
      return { ...c }
    },
    generatePdf: async () => { calls.push('pdf') },
    updateSession: async () => { calls.push('finalize') },
  }
  const storage = { getItem: () => null, setItem: noop }
  const context = vm.createContext({
    localStorage: storage, sessionStorage: storage, crypto: { randomUUID: () => 'unit' },
    navigator: { onLine: true }, FormData, confirm: () => true, console,
  })
  const modules = {
    vue: { ref, computed, nextTick, watch: noop, onMounted: noop, onBeforeUnmount: noop },
    'vue-router': { useRoute: () => ({ query: {} }), useRouter: () => ({}) },
    'lucide-vue-next': { Play: {}, Square: {}, Wifi: {}, WifiOff: {} },
    '../services/api.js': { api, request: async () => ({ results: rows.slice(20), next: null }) },
    '../composables/useCaptureReview.js': { useCaptureReview },
  }
  const component = new vm.SourceTextModule(script, {
    context, initializeImportMeta: meta => { meta.env = {} },
  })
  await component.link(name => {
    const exports = modules[name]
    return new vm.SyntheticModule(Object.keys(exports), function () {
      for (const [key, value] of Object.entries(exports)) this.setExport(key, value)
    }, { context })
  })
  await component.evaluate()
  const page = component.namespace.default.setup({}, { expose: noop })
  page.sessions.value = [session]
  page.selectedSession.value = '7'
  await page.fetchSessionObj(7)
  page.file.value = new Blob(['synthetic'])
  return { page, rows, session, api, calls }
}

test('worker upload acknowledges with tab ID and discovery only polls', async () => {
  const { page, rows, calls, session } = await setupPage(true)
  await page.upload('cmd')
  await page.fetchCaptures(7)
  rows.push({ id: 2, extracted_text: 'Worker result', status: 'done' })
  await page.fetchCaptures(7)
  assert.deepEqual(calls, ['upload', ['complete', 'cmd', 1, 'tab-unit']])
  assert.equal(page.extractedDrafts[2], 'Worker result')
  session.status = 'processing'
  await page.fetchProcessingStatus(7)
  assert.equal(page.sessionObj.value.status, 'processing')
})

test('explicit legacy mode cleans and falls back with machine-owned saves', async () => {
  const { page, calls } = await setupPage(false)
  await page.upload()
  assert.equal(calls[1], 'clean')
  assert.match(calls[2], /engine=gemini.*save=1/)
  assert.match(calls[3], /engine=tesseract.*save=1/)
  assert.equal(calls.length, 4)
})

test('missing mode pauses uploads and discovery', async () => {
  const { page, rows, calls } = await setupPage(undefined)
  await page.upload()
  await page.fetchCaptures(7)
  rows.push({ id: 2, status: 'queued' })
  await page.fetchCaptures(7)
  assert.match(page.uploadError.value, /mode unavailable/i)
  assert.deepEqual(calls, [])
})

test('all pages sync, polling preserves edits, PDF saves only the edited blank', async () => {
  const { page, rows, calls } = await setupPage(true)
  for (let id = 2; id <= 21; id++) rows.push({ id, extracted_text: 'OCR', status: 'done' })
  await page.fetchCaptures(7)
  rows[0].extracted_text = 'New backend OCR'
  page.review.edit(rows[20], '')
  await page.fetchCaptures(7)
  assert.equal(page.extractedDrafts[1], 'New backend OCR')
  assert.equal(page.extractedDrafts[21], '')
  await page.generateFinalPdf()
  assert.deepEqual(calls, [['patch', 21, ''], 'pdf', 'finalize'])
})

test('failed save retains draft and stops generation', async () => {
  const { page, rows, calls } = await setupPage(true, { failSave: true })
  await page.fetchCaptures(7)
  page.review.edit(rows[0], 'edited')
  await page.generateFinalPdf()
  assert.match(page.uploadError.value, /Could not save correction/)
  await page.fetchCaptures(7)
  assert.equal(page.extractedDrafts[1], 'edited')
  assert.equal(page.review.dirty[1], true)
  assert.deepEqual(calls, [['patch', 1, 'edited']])
})

test('edit during required save stays dirty and prevents finalization', async () => {
  const c = { id: 1, extracted_text: 'OCR' }
  const started = Promise.withResolvers()
  const response = Promise.withResolvers()
  const review = useCaptureReview(() => { started.resolve(); return response.promise }, noop)
  review.sync(c)
  review.edit(c, 'first')
  const preparation = review.preparePdf(async () => [c])
  await started.promise
  review.edit(c, 'newer')
  response.resolve({ id: 1, extracted_text: 'first' })
  await assert.rejects(preparation, /Newer edits/)
  assert.equal(review.drafts[1], 'newer')
  assert.equal(review.dirty[1], true)
})

test('poll started before save cannot replace newer persisted text', async () => {
  const { page, rows, api } = await setupPage(true)
  await page.fetchCaptures(7)
  const old = Promise.withResolvers()
  api.captures = () => old.promise
  const poll = page.fetchCaptures(7)
  page.review.edit(rows[0], 'saved')
  await page.review.save(rows[0])
  old.resolve([{ id: 1, extracted_text: 'stale' }])
  await poll
  assert.equal(page.extractedDrafts[1], 'saved')
  assert.equal(page.review.dirty[1], false)
})
