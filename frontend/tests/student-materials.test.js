import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'
import { compileScript, parse } from '@vue/compiler-sfc'
import { computed, ref } from 'vue'
import * as icons from 'lucide-vue-next'

async function setup(view, api, route = { query: {} }, request = async () => ({})) {
  const source = readFileSync(new URL('../src/views/' + view + '.vue', import.meta.url), 'utf8')
  const script = compileScript(parse(source).descriptor, { id: view }).content
  const context = vm.createContext({ URL, URLSearchParams })
  const imports = {
    vue: { ref, computed, onMounted() {}, watch() {} },
    'vue-router': { useRoute: () => route, useRouter: () => ({}) },
    '../composables/useAuth.js': { useAuth: () => ({ isStudent: ref(true) }) },
    '../services/api.js': { api, request, API_BASE: 'https://school.test/api' },
    'lucide-vue-next': icons,
  }
  const module = new vm.SourceTextModule(script, { context })
  await module.link(name => new vm.SyntheticModule(Object.keys(imports[name]), function () {
    for (const [k, v] of Object.entries(imports[name])) this.setExport(k, v)
  }, { context }))
  await module.evaluate()
  return module.namespace.default.setup({}, { expose() {} })
}

test('overview uses independent profile and PDF states, server total and newest five', async () => {
  const api = {}
  const page = await setup('StudentDashboard', api)
  assert.equal(page.profileState.value, 'loading')
  assert.equal(page.loading.value, true)
  api.pdfs = async () => ({ count: 43, results: Array.from({length:20}, (_, i) => ({ id: 43-i })) })
  await page.refresh()
  assert.equal(page.profileState.value, 'error')
  assert.equal(page.total.value, 43)
  assert.deepEqual(Array.from(page.pdfs.value, p => p.id), [43,42,41,40,39])
  for (const n of [0,1,2]) {
    api.me = async () => ({ role:'student', username:'Lee', enrollments:Array(n).fill({}), enrollment:null })
    await page.loadEnrollment()
    assert.equal(page.classes.value.length, n)
    assert.equal(page.identity.value, 'Lee')
  }
  api.pdfs = async () => { throw Error() }
  await page.fetchData()
  assert.ok(page.error.value)
  assert.equal(page.profileState.value, 'ready')
  api.pdfs = async () => ({count:0, results:[]})
  await page.fetchData()
  assert.equal(page.total.value, 0)
  assert.equal(page.pdfs.value.length, 0)
})

test('archive combines exact ID and search, discards stale pages and resets pagination', async () => {
  const route = {query:{course_id:'17'}}
  const requests = []
  const request = url => new Promise(resolve => requests.push({url,resolve}))
  const page = await setup('PdfArchive', {}, route, request)
  page.search.value = 'DSP & Math'
  const first = page.fetchPdfs()
  const url = new URL(requests[0].url, 'https://school.test')
  assert.deepEqual(Object.fromEntries(url.searchParams), {search:'DSP & Math', course_id:'17'})
  requests[0].resolve({results:[{id:3}], next:'next-page'})
  await first
  const stale = page.loadMorePdfs()
  assert.equal(requests[1].url, 'next-page')
  page.search.value = 'Physics'
  const fresh = page.fetchPdfs()
  assert.equal(page.pdfNext.value, null)
  requests[2].resolve({results:[{id:5}], next:null})
  requests[1].resolve({results:[{id:99}], next:'old-page'})
  await Promise.all([fresh, stale])
  assert.deepEqual(Array.from(page.pdfs.value, p => p.id), [5])
  assert.equal(page.pdfNext.value, null)
  assert.equal(page.pdfDownloadUrl({id:5}), 'https://school.test/api/pdfs/5/download/')
  assert.equal(page.pdfDownloadUrl({id:5}, true), 'https://school.test/api/pdfs/5/download/?download=1')
})
