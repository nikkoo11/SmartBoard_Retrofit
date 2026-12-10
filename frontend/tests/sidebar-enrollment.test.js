import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import vm from 'node:vm'
import { compileScript, parse } from '@vue/compiler-sfc'
import { computed, nextTick, ref, watch } from 'vue'

const source = readFileSync(new URL('../src/components/AppSidebar.vue', import.meta.url), 'utf8')
const script = compileScript(parse(source).descriptor, { id: 'sidebar-test' }).content
const section = { to: '/student#my-section' }
const noop = () => {}

test('enrollment navigation waits for drawer dismissal only on a mobile same-link click', async () => {
  const route = { fullPath: section.to, hash: '#my-section' }
  const drawer = ref(false)
  let inert = false
  let focuses = 0
  // Model the parent DOM patch on Vue's scheduler, not synchronously with emit.
  const stop = watch(drawer, open => { inert = open }, { flush: 'post' })
  const context = vm.createContext({
    window: { matchMedia: () => ({ matches: true }) },
    document: { getElementById: id => ({ focus() {
      assert.equal(id, 'my-section')
      assert.equal(inert, false)
      focuses++
    } }) },
  })
  const imports = {
    vue: { computed, nextTick, ref, watch, onMounted: noop, onBeforeUnmount: noop },
    'vue-router': { useRoute: () => route },
    '../composables/useAuth.js': { useAuth: () => ({}) },
    '../config/sidebarMenu.js': { getSidebarMenu: () => [] },
    'lucide-vue-next': Object.fromEntries(['Monitor','PanelLeftClose','PanelLeftOpen','Menu','X','LogOut'].map(key => [key, {}])),
  }
  const module = new vm.SourceTextModule(script, { context })
  await module.link(name => new vm.SyntheticModule(Object.keys(imports[name]), function () {
    for (const [key, value] of Object.entries(imports[name])) this.setExport(key, value)
  }, { context }))
  await module.evaluate()
  const page = module.namespace.default.setup({}, { expose: noop, emit(name, open) {
    if (name === 'drawer-change') drawer.value = open
  } })
  page.mobileOpen.value = true
  await nextTick()
  assert.equal(inert, true)
  const click = page.handleNavigation(section)
  assert.equal(page.mobileOpen.value, false)
  assert.equal(focuses, 0)
  await click
  assert.equal(focuses, 1)
  page.mobile.value = false
  page.handleNavigation(section)
  assert.equal(focuses, 2)
  route.fullPath = '/archive'
  route.hash = ''
  await page.handleNavigation(section)
  assert.equal(focuses, 2) // The destination component owns focus on arrival.
  stop()
})
