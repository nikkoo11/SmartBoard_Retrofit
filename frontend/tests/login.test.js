import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { parse } from 'vue/compiler-sfc'
import { ref, computed } from 'vue'

const source = readFileSync(new URL('../src/views/Login.vue', import.meta.url), 'utf8')
const { descriptor } = parse(source)
// Exercise the component's setup with isolated auth and router boundaries.
const setup = new Function('ref', 'computed', 'useRoute', 'useRouter', 'useAuth',
  descriptor.scriptSetup.content.replace(/^import .*$/gm, '') +
  '\nreturn { username, password, handleSubmit, message }')

function harness(account, failure) {
  const calls = [], destinations = []
  const user = ref(null), loading = ref(false)
  const login = async (...credentials) => {
    calls.push(credentials)
    loading.value = true
    await Promise.resolve()
    loading.value = false
    if (failure) throw failure
    user.value = account
  }
  const form = setup(ref, computed, () => ({ query: {} }),
    () => ({ push: path => destinations.push(path) }), () => ({ user, loading, login }))
  form.username.value = 'example'
  form.password.value = 'test password'
  return { form, calls, destinations }
}

for (const [role, status, path] of [
  ['admin', null, '/admin'], ['teacher', 'approved', '/teacher'], ['student', null, '/student'],
  [null, 'pending', '/pending-approval'], [null, 'rejected', '/application-rejected'],
]) {
  test('single password submission redirects to ' + path, async () => {
    const { form, calls, destinations } = harness({ role, teacher_approval_status: status })
    const identifier = role === 'student' ? 'student@example.test' : 'example'
    form.username.value = identifier
    await Promise.all([form.handleSubmit(), form.handleSubmit()])
    assert.deepEqual(calls, [[identifier, 'test password']])
    assert.deepEqual(destinations, [path])
  })
}

test('invalid credentials and connection errors have safe messages', async () => {
  for (const [failure, expected] of [
    [Object.assign(new Error('private detail'), { status: 401 }), 'Invalid username or password.'],
    [new TypeError('private detail'), 'Unable to connect. Check your connection and try again.'],
  ]) {
    const { form, destinations } = harness(null, failure)
    await form.handleSubmit()
    assert.equal(form.message.value, expected)
    assert.deepEqual(destinations, [])
  }
})

test('unified form exposes only supported actions', () => {
  const html = descriptor.template.content
  assert.doesNotMatch(html, /role-toggle|loginRole|Google|role="tab"/i)
  assert.match(html, /type="button"[^>]*@click="showPassword = !showPassword"/)
  assert.match(html, /:type="showPassword \? 'text' : 'password'"/)
  assert.match(html, /to="\/register"/)
  assert.match(html, /autocomplete="username"/)
  assert.match(html, /for="username"[^>]*>Username or email<\/label>/)
  assert.match(html, /placeholder="Enter your username or email"/)
})
