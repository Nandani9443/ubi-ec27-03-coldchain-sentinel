import axios from 'axios'

export const API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000'

const api = axios.create({ baseURL: API_BASE_URL, timeout: 20000 })
const refreshClient = axios.create({ baseURL: API_BASE_URL, timeout: 20000 })

let accessToken = sessionStorage.getItem('ccs.access')
let refreshToken = sessionStorage.getItem('ccs.refresh')
let refreshRequest
let onSessionExpired = () => {}

export function setTokens(tokens) {
  accessToken = tokens.access_token
  refreshToken = tokens.refresh_token
  sessionStorage.setItem('ccs.access', accessToken)
  sessionStorage.setItem('ccs.refresh', refreshToken)
}

export function clearTokens() {
  accessToken = null
  refreshToken = null
  sessionStorage.removeItem('ccs.access')
  sessionStorage.removeItem('ccs.refresh')
}

export function setSessionExpiredHandler(handler) {
  onSessionExpired = handler
}

api.interceptors.request.use((config) => {
  if (accessToken) config.headers.Authorization = `Bearer ${accessToken}`
  return config
})

api.interceptors.response.use(
  (response) => response,
  async (error) => {
    const request = error.config
    const isTokenEndpoint = /^\/auth\/(login|register|refresh|logout)(?:$|\?)/.test(request?.url || '')
    if (error.response?.status !== 401 || !refreshToken || isTokenEndpoint || request?._retried) {
      return Promise.reject(error)
    }

    request._retried = true
    try {
      refreshRequest ??= refreshClient
        .post('/auth/refresh', { refresh_token: refreshToken })
        .then(({ data }) => {
          setTokens(data)
          return data.access_token
        })
        .finally(() => {
          refreshRequest = undefined
        })
      const nextAccessToken = await refreshRequest
      request.headers.Authorization = `Bearer ${nextAccessToken}`
      return api(request)
    } catch (refreshError) {
      clearTokens()
      onSessionExpired()
      return Promise.reject(refreshError)
    }
  },
)

export default api
