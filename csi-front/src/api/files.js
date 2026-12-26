import service, { request } from '@/utils/request'
import { getAuthState } from '@/stores/auth'
import { safeMode } from '@/stores/safeMode'

const quiet = { silent: true }
const base = '/files'
export const fileApi = {
  capabilities: () => request.get(base + '/capabilities', null, quiet),
  search: (data, references, signal) => request.post(base + (references ? '/references/search' : '/search'), data, { signal, ...quiet }),
  detail: id => request.get(base + '/' + id, null, quiet),
  references: (id, cursor) => request.get(base + '/' + id + '/references', { cursor }, quiet),
  resolve: ids => request.post(base + '/references/resolve', { ref_ids: ids }, quiet),
  owners: (data, signal) => request.post(base + '/references/owners', data, { withCredentials: true, signal, ...quiet }),
  detach: (id, version) => request.post(base + '/references/' + id + '/detach', { version }),
  access: (id, purpose) => request.post(base + '/references/' + id + '/access', { purpose }, { withCredentials: true, ...quiet }),
  summary: () => request.get(base + '/maintenance/summary', null, quiet),
  job: id => request.get(base + '/maintenance/jobs/' + id),
  control: (id, action) => request.post(base + '/maintenance/jobs/' + id + '/actions', { action }),
  repeat: job => request.post(base + '/maintenance/jobs', { job_id: job.id, plan_id: job.plan_id }),
  uploads: () => request.get(base + '/uploads', null, quiet),
  upload: data => request.post(base + '/uploads', data, quiet),
  progress: id => request.get(base + '/uploads/' + id, null, quiet),
  receive: (id, file, onUploadProgress, signal) => request.put(base + '/uploads/' + id + '/content', file, {
    timeout: 900000, onUploadProgress, signal, headers: { 'Content-Type': 'application/octet-stream' }, ...quiet
  }),
  complete: id => request.post(base + '/uploads/' + id + '/complete', {}, { timeout: 900000, ...quiet }),
  cancel: id => request.delete(base + '/uploads/' + id, quiet)
}

/** """只拼接匹配当前接口的相对路径，绝不访问响应中附带的第三方站点。""" */
export function mediaPath(id, purpose) {
  if (!/^[a-f0-9]{32}$/.test(id) || !['thumbnail', 'preview', 'download'].includes(purpose)) throw new Error('文件标识无效')
  return service.defaults.baseURL.replace(/\/$/, '') + '/files/content/' + id + '/' + purpose
}

/** """只用后端返回的本机批次标识和引用标识拼接预览入口，票据保存在 HttpOnly Cookie。""" */
export function batchPath(ticket, id) {
  if (!/^\/files\/content\/batch\/[0-9a-f]{32}$/.test(ticket?.path) || !/^[0-9a-f]{32}$/.test(id)) return ''
  const path = service.defaults.baseURL.replace(/\/$/, '') + ticket.path + '/' + id + '/preview'
  return new URL(path, window.location.origin).href
}

/** """图片使用原有 Bearer 身份读入内存，调用方离开时释放对象地址。""" */
export async function readImage(id, purpose, signal) {
  const headers = { Authorization: 'Bearer ' + getAuthState().accessToken }
  if (safeMode.value) headers['X-Safe-Mode'] = '1'
  let path
  if (purpose === 'member-avatar' && /^-[1-9]\d{0,18}$/.test(id?.cid) && /^[1-9]\d{0,18}$/.test(id?.uid)) {
    path = service.defaults.baseURL.replace(/\/$/, '') + '/message/conversations/telegram/' + id.cid + '/users/' + id.uid + '/avatar'
  } else path = mediaPath(id, purpose)
  const response = await fetch(path, { headers, signal, cache: 'no-store', redirect: 'error' })
  if (!response.ok || !/^image\/(png|jpeg|webp|gif|bmp)$/.test(response.headers.get('content-type') || '')) {
    throw new Error('暂无可用预览')
  }
  return URL.createObjectURL(await response.blob())
}

/** """下载时临时申请访问入口，地址中不携带登录凭据。""" */
export async function downloadFile(item) {
  if (!item?.actions.includes('download')) throw new Error('无下载权限')
  await fileApi.access(item.reference.id, 'download')
  const link = document.createElement('a')
  link.href = mediaPath(item.reference.id, 'download')
  link.download = item.reference.name || '文件'
  link.rel = 'noreferrer'
  link.click()
}
