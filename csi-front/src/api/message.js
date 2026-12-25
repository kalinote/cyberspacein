import { request } from '@/utils/request'

const base = '/message/conversations/telegram/'
export const messageApi = {
  detail: uuid => request.get('/message/detail/' + encodeURIComponent(uuid)),
  info: cid => request.get(base + encodeURIComponent(cid)),
  stream: (cid, params) => request.get(base + encodeURIComponent(cid) + '/stream', params, { silent: true }),
  members: (cid, params) => request.get(base + encodeURIComponent(cid) + '/members', params),
  replies: (uuid, page) => request.get('/message/' + encodeURIComponent(uuid) + '/replies', { page }),
}
