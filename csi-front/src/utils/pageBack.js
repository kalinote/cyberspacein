const parents = {
  '/action/runtime': '/action/tasks',
  '/action/component-tasks': '/action/tasks',
  '/studio/targets': '/target',
  '/agent/tasks': '/agent/sessions',
  '/evidence/chains': '/target/evidence',
  '/action/tasks': '/action',
  '/system/permissions': '/system',
}

/**
 * 优先恢复有权访问的站内来源，直达链接按当前模块回退。
 * @param {object} router 当前路由器。
 * @param {Function} hasPerm 复核当前账号的页面权限。
 * @param {boolean} mobile 手机端无上级时继续使用移动导航的可见菜单。
 * @returns {boolean} 是否已发起导航。
 */
export function returnToPage(router, hasPerm, mobile = false) {
  const { path, fullPath, name, params, query } = router.currentRoute.value
  const back = router.options.history.state?.back
  if (name === 'files' && params.fileId) {
    if (/^\/files(?:[?#]|$)/.test(back || '')) router.back()
    else router.replace({ path: '/files', query })
    return true
  }
  if (typeof back === 'string' && /^\/(?!\/)/.test(back) && back !== fullPath) {
    const previous = router.resolve(back)
    if (previous.matched.length && !['login', '403'].includes(previous.name)
      && (!previous.meta.requiresAuth || hasPerm(previous.meta.pagePermission))) {
      router.back()
      return true
    }
  }
  const [, area, section] = path.split('/')
  const parent = parents[path] || (area === 'agent' && params.taskId ? '/agent/tasks' : null)
  const group = area === 'details'
    ? ({ platform: '/platforms', wiki: '/target/wiki' })[section] || '/search'
    : ({ action: '/action', agent: '/agent', target: '/target' })[area]
  const candidates = mobile ? [parent] : [parent, group, '/', '/search', '/action', '/target', '/agent']
  for (const target of candidates) {
    if (!target || target === path) continue
    const page = router.resolve(target)
    if (page.matched.length && hasPerm(page.meta.pagePermission)) {
      router.replace(target)
      return true
    }
  }
  if (mobile) return false
  router.replace('/403')
  return true
}
