import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'
import { compileScript, parse } from '@vue/compiler-sfc'
import { computed, ref } from 'vue'
import { getSidebarMenu } from '../src/config/sidebarMenu.js'

const source = readFileSync(new URL('../src/views/MyClasses.vue', import.meta.url), 'utf8')
const script = compileScript(parse(source).descriptor, { id: 'my-classes-test' }).content

async function setup(api) {
  const context = vm.createContext({})
  const imports = { vue: { ref, computed, onMounted() {} }, '../services/api.js': { api } }
  const module = new vm.SourceTextModule(script, { context })
  await module.link(name => new vm.SyntheticModule(Object.keys(imports[name]), function () {
    for (const [key, value] of Object.entries(imports[name])) this.setExport(key, value)
  }, { context }))
  await module.evaluate()
  return module.namespace.default.setup({}, { expose() {} })
}

test('My Classes is the second professor destination and exclusive to that role', () => {
  assert.equal(getSidebarMenu('teacher')[1].to, '/my-classes')
  for (const role of ['admin', 'student', null]) {
    assert.equal(getSidebarMenu(role).some(item => item.to === '/my-classes'), false)
  }
})

test('assigned class loading, failure, retry, empty state and counts use only returned records', async () => {
  const api = { myClasses: async () => { throw Error() } }
  const page = await setup(api)
  assert.equal(page.loading.value, true)
  await page.load()
  assert.match(page.error.value, /could not be loaded/)
  api.myClasses = async () => []
  await page.load()
  assert.equal(page.error.value, '')
  assert.equal(page.studentCount.value, 0)
  api.myClasses = async () => [{ id: 4, student_count: 2 }, { id: 7, student_count: 3 }]
  await page.load()
  assert.equal(page.studentCount.value, 5)
  assert.equal(page.classes.value.length, 2)
})
