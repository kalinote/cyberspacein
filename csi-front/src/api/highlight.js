import { request } from '@/utils/request'

export const highlightApi = {
  setHighlight(entityType, uuid, data) {
    if (entityType === 'message') return request.put(`/message/${uuid}/highlight`, data)
    return request.put(`/highlight/${entityType}/${uuid}`, data)
  }
}
