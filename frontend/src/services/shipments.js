import api from './api'

export const listShipments = (params = {}) => api.get('/shipments', { params })
export const getShipment = (id) => api.get(`/shipments/${encodeURIComponent(id)}`)
export const getExcursions = (id) => api.get(`/shipments/${encodeURIComponent(id)}/excursions`)
export const getSummary = (id) => api.get(`/shipments/${encodeURIComponent(id)}/summary`)
export const createRecommendation = (id) =>
  api.post(`/dispositions/${encodeURIComponent(id)}/agent-recommend`, null, { timeout: 300000 })
export const getDispositionAgentTrace = (dispositionId) =>
  api.get(`/dispositions/${encodeURIComponent(dispositionId)}/agent-trace`)
export const decideDisposition = (id, payload) => api.post(`/dispositions/${id}/approve`, payload)

export async function listShipmentPages(pageSize = 100) {
  const results = []
  let skip = 0
  while (true) {
    const { data } = await listShipments({ skip, limit: pageSize })
    results.push(...data)
    if (data.length < pageSize) return results
    skip += pageSize
  }
}
