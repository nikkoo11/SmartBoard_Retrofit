import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'
import { compileScript, parse } from '@vue/compiler-sfc'
import { ref } from 'vue'
import { getSidebarMenu } from '../src/config/sidebarMenu.js'

const source = readFileSync(new URL('../src/views/StudentClasses.vue', import.meta.url), 'utf8')
const script = compileScript(parse(source).descriptor, { id: 'student-classes-test' }).content

async function setup(api) {
  const context = vm.createContext({})
  const imports = {
    vue: { ref, onMounted() {} }, 'lucide-vue-next': { ArrowRight: {}, BookOpen: {} },
    '../services/api.js': { api },
  }
  const module = new vm.SourceTextModule(script, { context })
  await module.link(name => new vm.SyntheticModule(Object.keys(imports[name]), function () {
    for (const [key, value] of Object.entries(imports[name])) this.setExport(key, value)
  }, { context }))
  await module.evaluate()
  return module.namespace.default.setup({}, { expose() {} })
}

test('student navigation uses distinct role-scoped pages and redirects the old hash', () => {
  const router = readFileSync(new URL('../src/router/index.js', import.meta.url), 'utf8')
  assert.deepEqual(getSidebarMenu('student').slice(0, 4).map(i => i.to),
    ['/student', '/student/classes', '/archive', '/assistant'])
  assert.ok(router.includes("path: '/student/classes', component: StudentClasses, meta: { roles: ['student']"))
  assert.ok(router.includes("path: '/my-classes', component: MyClasses, meta: { roles: ['teacher']"))
  assert.ok(router.includes("to.path === '/student' && to.hash === '#my-section'"))
  assert.ok(router.includes("return { path: '/student/classes', replace: true }"))
  assert.ok(source.includes("path: '/archive', query: { course_id: course.id }"))
})

test('join refresh replaces membership list, including duplicate success', async () => {
  let courses = []
  let reads = 0
  let joins = 0
  const api = {
    async me() { reads++; return { role: 'student', enrollment: null, enrollments: [...courses] } },
    async joinSection({ code }) {
      joins++
      if (!courses.some(c => c.id === Number(code))) courses.push({ id: Number(code) })
      return { detail: joins === 3 ? 'Already enrolled in this section.' : 'Successfully enrolled in section.' }
    },
  }
  const page = await setup(api)
  await page.load()
  assert.equal(page.classes.value.length, 0)
  for (const id of [1, 2, 2]) {
    page.code.value = String(id)
    await Promise.all([page.join(), page.join()])
    assert.equal(page.classes.value.length, id)
  }
  assert.deepEqual(Array.from(page.classes.value, c => c.id), [1, 2])
  assert.match(page.feedback.value, /Already enrolled/)
  assert.equal(joins, 3)
  assert.equal(reads, 4)
})

test('profile retry, invalid code and network failures do not invent memberships', async () => {
  const api = { me: async () => { throw Error() } }
  const page = await setup(api)
  await page.load()
  assert.equal(page.state.value, 'error')
  api.me = async () => ({ role: 'student', enrollments: [] })
  await page.load()
  assert.equal(page.state.value, 'ready')
  for (const [err, message] of [[{status:400}, /invalid/], [Error(), /connection/]]) {
    api.joinSection = async () => { throw err }
    page.code.value = 'bad'
    await page.join()
    assert.match(page.error.value, message)
    assert.equal(page.submitting.value, false)
    assert.equal(page.classes.value.length, 0)
  }
})
