// Run against an existing production bundle; no backend or provider is contacted.
// Arguments: playwright-core directory, browser executable, bundle directory, screenshot directory.
const [driver, executablePath, bundle, screenshots] = process.argv.slice(2)
const { chromium } = require(driver)
const assert = require('node:assert/strict')
const path = require('node:path')
const origin = 'http://localhost:5173'
const trusted = 'https://accounts.google.com/o/oauth2/v2/auth?mock=1'
const recovery = 'Google sign-in was not completed. Please try again or sign in with your password.'

async function run() {
  const browser = await chromium.launch({ executablePath, headless: true })
  try {
    const page = await browser.newPage()
    let account = null, available = true, statusCode = 200, reply = trusted
    let release, linkCode = 200, starts = 0, links = 0, navigated = 0
    let pendingResponse
    await page.route('**/*', async route => {
      const req = route.request()
      const url = new URL(req.url())
      if (req.url() === trusted) {
        navigated++
        return route.fulfill({ body: 'Mock provider' })
      }
      if (url.pathname.startsWith('/api/')) {
        let json = {}, status = 200
        switch (url.pathname.slice(4)) {
          case '/auth/me/': json = account || {}; status = account ? 200 : 401; break
          case '/csrf-token/': json = { csrfToken: 'mock' }; break
          case '/auth/google/status/': json = { available }; status = statusCode; break
          case '/auth/google/start/':
          case '/auth/google/link/':
            assert.equal(req.method(), 'POST')
            assert.equal(req.headers()['x-csrftoken'], 'mock')
            if (url.pathname.endsWith('/link/')) {
              links++
              assert.deepEqual(req.postDataJSON(), { password: 'mock-password' })
              status = linkCode
            } else starts++
            if (pendingResponse) await pendingResponse
            json = { authorization_url: reply }; break
          case '/auth/login/':
            account = { id: 1, role: 'student', username: 'student' }; json = { user: account }; break
        }
        return route.fulfill({ status, json })
      }
      if (url.origin !== origin) return route.abort()
      return route.fulfill({ path: path.join(bundle, url.pathname.startsWith('/assets/') ? url.pathname : 'index.html') })
    })
    const go = target => page.goto(origin + target)
    const google = page.getByRole('button', { name: 'Continue with Google' })
    for (const [name, width, height] of [['mobile',375,667],['tablet',768,900],['desktop',1280,800]]) {
      await page.setViewportSize({ width, height })
      await go('/login')
      await google.waitFor()
      await page.locator('.btn-login').focus()
      await page.keyboard.press('Tab')
      assert(await google.evaluate(el => el === document.activeElement))
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
      await page.screenshot({ path: path.join(screenshots, name + '.png') })
    }
    await page.setViewportSize({ width: 375, height: 330 })
    await page.getByRole('link', { name: 'Register' }).scrollIntoViewIfNeeded()
    assert(await page.getByRole('link', {name:'Register'}).evaluate(el => el.getBoundingClientRect().bottom <= innerHeight))
    pendingResponse = new Promise(resolve => { release = resolve })
    reply = 'https://accounts.google.com.evil.invalid/o/oauth2/v2/auth'
    await google.click()
    const busy = page.getByRole('button', {name:'Opening Google…'})
    assert(await busy.isDisabled())
    await busy.evaluate(el => el.form.requestSubmit())
    release()
    await page.getByRole('alert').waitFor()
    assert.equal(starts, 1)
    assert.equal(navigated, 0)
    reply = trusted
    await google.click()
    await page.waitForURL(trusted)
    await go('/login?google=not_completed')
    await page.waitForURL(origin + '/login')
    assert.equal(await page.getByRole('alert').textContent(), recovery)
    for (const [flag, code] of [[false,200],[true,503]]) {
      available = flag; statusCode = code
      const response = page.waitForResponse(r => r.url().endsWith('/google/status/'))
      await go('/account')
      await response
      await page.waitForURL(url => url.pathname === '/login')
      assert.equal(await google.count(), 0)
      await go('/login?registered=1&google=not_completed')
      await page.waitForURL(origin + '/login?registered=1')
      assert.equal(await page.locator('.divider, .notice').count(), 0)
      assert.equal(await page.getByRole('link', { name: 'Register' }).count(), 1)
    }
    await page.locator('#username').fill('student')
    await page.locator('#password').fill('mock-password')
    await page.locator('.btn-login').click()
    await page.waitForURL(origin + '/student')
    await page.locator('.sb-user').waitFor({ state: 'attached' })
    assert.equal(await page.locator('.sb-user').evaluate(el => el.tagName), 'DIV')
    assert.equal(await page.getByText('Account settings', {exact:true}).count(), 0)
    available = false
    statusCode = 200
    for (const [role, status, dest] of [['admin',null,'admin'],['teacher','approved','teacher'],['student',null,'student'],[null,'pending','pending-approval'],[null,'rejected','application-rejected']]) {
      account = { id: 1, role, teacher_approval_status: status }
      await go('/account')
      await page.waitForURL(origin + '/' + dest)
    }
    await go('/login?google=not_completed')
    await page.waitForURL(origin + '/application-rejected')
    assert.equal(await page.getByText(recovery).count(), 0)
    available = true
    account = { id: 1, role: 'student' }
    await go('/account')
    const pw = page.getByLabel('Current account password')
    await pw.fill('mock-password')
    linkCode = 403
    await page.getByRole('button', {name:'Link Google account'}).click()
    await page.getByRole('alert').waitFor()
    assert.equal(await pw.inputValue(), '')
    linkCode = 200
    await pw.fill('mock-password')
    await page.getByRole('button', {name:'Link Google account'}).click()
    await page.waitForURL(trusted)
    assert.equal(links, 2)
    await go('/login?google=not_completed')
    await page.waitForURL(origin + '/account')
    assert.equal(await page.getByRole('alert').textContent(), recovery)
    for (const [role, status, dest] of [['admin',null,'admin'],['teacher','approved','teacher'],['student',null,'student'],[null,'pending','pending-approval'],[null,'rejected','application-rejected']]) {
      account = { id: 1, role, teacher_approval_status: status }
      await go('/login')
      await page.waitForURL(origin + '/' + dest)
    }
    console.log('Mocked Google browser checks passed.')
  } finally {
    await browser.close()
  }
}
run().catch(err => { console.error(err); process.exitCode = 1 })
