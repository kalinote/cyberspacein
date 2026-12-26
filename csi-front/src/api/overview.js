import { request } from '@/utils/request'

export const overviewApi = {
  getSummaryStatus(config) {
    return request.get('/overview/summary-status', null, config)
  },
  getPlatformStatus() {
    return request.get('/overview/platform-status')
  },
  getNewDataStatus(params) {
    return request.get('/overview/new-data-status', params)
  },
  getLatestIntelligence(params, config) {
    return request.get('/overview/latest-intelligence', params, config)
  }
}
