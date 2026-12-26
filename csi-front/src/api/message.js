import { request } from '@/utils/request'

const base = '/message/conversations/telegram/'
export const messageApi = {
  detail: uuid => request.get('/message/detail/' + encodeURIComponent(uuid), null, { silent: true }),
  history: (uuid, page) => request.get('/message/' + encodeURIComponent(uuid) + '/history', { page }, { silent: true }),
  closeSnapshot: token => token && token !== 'start' && request.post('/message/snapshots/close', null,
    { params: { snapshot: token }, silent: true }).catch(() => { /* 断线后由短期租约回收。 */ }),
  info: cid => request.get(base + encodeURIComponent(cid)),
  stream: (cid, params) => request.get(base + encodeURIComponent(cid) + '/stream', params, { silent: true }),
  members: (cid, params) => request.get(base + encodeURIComponent(cid) + '/members', params),
  user: (cid, uid, signal) => request.get(base + encodeURIComponent(cid) + '/users/' + encodeURIComponent(uid), null, { silent: true, signal }),
  decide: (item, action) => request.put('/message/' + encodeURIComponent(item.uuid) + '/decision', {
    action, message_id: item.message_id, version: item.edit_at || item.publish_at
  }),
  replies: (uuid, page) => request.get('/message/' + encodeURIComponent(uuid) + '/replies', { page }),
}
