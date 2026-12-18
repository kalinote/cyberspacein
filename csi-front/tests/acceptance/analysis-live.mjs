// 由后端隔离库验收启动，分析与登录请求必须经本机 API，不向业务站点发送请求。
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { existsSync } from 'node:fs'
import { join } from 'node:path'

const { chromium } = createRequire(import.meta.url)('playwright')
const dist = process.env.ANALYSIS_LOCAL_DIST
const output = process.env.ANALYSIS_UI_DIR
const port = Number(process.env.ANALYSIS_LOCAL_PORT)
assert.ok(port > 0 && port <= 65535 && Number.isInteger(port))
const base = 'http://127.0.0.1:' + port
const auth = {
  accessToken: process.env.ANALYSIS_LOCAL_TOKEN, sessionId: process.env.ANALYSIS_LOCAL_SESSION,
  user: { uuid: 'user' },
}
assert.ok(auth.accessToken && auth.sessionId)
const browser = await chromium.launch({ headless: true, channel: 'chrome' })
try {
  for (const mobile of [false, true]) {
    const name = mobile ? '手机' : '桌面'
    const context = await browser.newContext({
      viewport: mobile ? { width: 390, height: 844 } : { width: 1440, height: 1000 },
      isMobile: mobile, hasTouch: mobile, deviceScaleFactor: 1, locale: 'zh-CN', serviceWorkers: 'block',
    })
    const page = await context.newPage()
    page.setDefaultTimeout(20000)
    const errors = []
    const requests = []
    let streams = 0
    page.on('pageerror', err => errors.push(err.message))
    page.on('response', response => {
      const path = new URL(response.url()).pathname
      if (!path.startsWith('/api/v1/')) return
      requests.push([response.request().method(), path, response.status()])
      if (!response.ok()) errors.push(path + ' ' + response.status())
      if (response.headers()['content-type']?.includes('text/event-stream')) streams++
    })
    await page.addInitScript(auth => localStorage.setItem('csi_auth_v2', JSON.stringify(auth)), auth)
    await context.route('**/*', route => {
      const request = route.request()
      const url = new URL(request.url())
      if (url.origin !== base) return route.abort()
      const path = url.pathname
      if (path === '/api/v1/auth/me' || path.startsWith('/api/v1/agent/')) return route.continue()
      if (path.startsWith('/api/v1/')) return route.fulfill({ json: { code: 0, data: [] } })
      if (/^\/(?:assets|brand)\/[\w.-]+$/.test(path) && existsSync(join(dist, path))) return route.fulfill({ path: join(dist, path) })
      if (request.resourceType() === 'document') return route.fulfill({ path: join(dist, 'index.html') })
      return route.abort()
    })
    const button = text => page.getByRole('button', { name: text, exact: true })
    try {
      await page.goto(base + '/agent/tasks')
      await button('新建调查').click()
      const dialog = page.getByRole('dialog', { name: '运行分析引擎' })
      await dialog.getByPlaceholder('用于查找任务和区分报告版本').fill(name + '活动时间核实')
      await dialog.getByPlaceholder('需要核实的核心问题').fill('核实活动正式启动日期')
      await dialog.getByPlaceholder('时间区间、可用来源和排除项').fill('活动公告和报道')
      await dialog.getByPlaceholder('交付内容和判断完成的标准').fill('区分筹备与正式启动，逐条给出证据')
      await button('确定运行').click()
      await page.getByRole('link', { name: /处理审批/ }).click()
      await button('批准').click()
      await page.getByText('完成调查', { exact: true }).first().waitFor()
      assert.ok(streams > 0, '会话未收到真实事件流')
      if (mobile) await button('资料').click()
      await page.getByRole('link', { name: /查看调查与报告/ }).first().click()
      await page.getByText('调查报告 · 第 1 版').waitFor()
      await button('提交审核').click()
      await page.getByText('已核对原文及反证，确认此事实', { exact: true }).click()
      await button('确认发布').click()
      await page.getByText('已发布第 1 版', { exact: true }).waitFor()
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1))
      assert.deepEqual(errors, [])
      await page.locator('.el-message').first().waitFor({ state: 'hidden' })
      await page.getByText('调查报告 · 第 1 版').evaluate(el => el.scrollIntoView({ block: 'center' }))
      if (output) await page.screenshot({ path: join(output, 'analysis-live-' + (mobile ? 'mobile' : 'desktop') + '.png'), animations: 'disabled' })
      console.log(name, '真实 HTTP 调查、审批、事件、审核与发布通过，事件流连接数', streams)
    } catch (error) {
      console.error(name, requests.slice(-18), errors, (await page.locator('body').innerText()).slice(-1000))
      throw error
    } finally {
      await context.close()
    }
  }
} finally {
  await browser.close()
}
