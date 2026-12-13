import { request } from '@/utils/request'

export const articleApi = {
  saveSafeContent: (uuid, data) => request.put(`/article/${encodeURIComponent(uuid)}/safe-content`, data),
  getArticleDetail(uuid) {
    return request.get(`/article/detail/${uuid}`)
  },
  setHighlight(uuid, data) {
    return request.put(`/article/highlight/${uuid}`, data)
  }
}
