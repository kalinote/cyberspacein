import { request } from '@/utils/request'

export const platformApi = {
  credentialStatus(scope, id) {
    const base = scope === 'account' ? '/action/accounts' : '/platform'
    return request.get(`${base}/${encodeURIComponent(id)}/credentials`, {}, { silent: true })
  },
  changeCredentials(scope, id, data) {
    const base = scope === 'account' ? '/action/accounts' : '/platform'
    return request.patch(`${base}/${encodeURIComponent(id)}/credentials`, data, { silent: true })
  },
  deletePlatform: id => request.delete(`/platform/${encodeURIComponent(id)}`),
  // 获取平台列表
  getPlatformList(params = { page: 1, page_size: 10 }) {
    return request.get('/platform/list', params)
  },
  // 获取平台详情
  getPlatformDetail(platformId) {
    return request.get(`/platform/detail/${platformId}`)
  },
  getPlatformNewDataStatus(platformId, params = {}) {
    return request.get(`/platform/${platformId}/new-data-status`, params)
  },
  // 创建平台
  createPlatform(data) {
    return request.post('/platform', data)
  },
  getPlatformFilterPlatforms() {
    return request.get('/platform/filter/platforms')
  },
  getPlatformFilterSubCategory() {
    return request.get('/platform/filter/sub_category')
  }
}
