import { createContext, useContext, useEffect, useMemo, useState } from 'react'
import api, { clearTokens, setSessionExpiredHandler, setTokens } from '../services/api'

const AuthContext = createContext(null)

export function AuthProvider({ children }) {
  const [user, setUser] = useState(null)
  const [checkingSession, setCheckingSession] = useState(true)

  useEffect(() => {
    setSessionExpiredHandler(() => setUser(null))
    if (!sessionStorage.getItem('ccs.access')) {
      setCheckingSession(false)
      return undefined
    }
    api.get('/auth/me')
      .then(({ data }) => setUser(data))
      .catch(() => clearTokens())
      .finally(() => setCheckingSession(false))
    return () => setSessionExpiredHandler(() => {})
  }, [])

  async function login(email, password) {
    const body = new URLSearchParams({ username: email, password })
    const { data: tokens } = await api.post('/auth/login', body, {
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    })
    setTokens(tokens)
    try {
      const { data } = await api.get('/auth/me')
      setUser(data)
      return data
    } catch (error) {
      clearTokens()
      throw error
    }
  }

  async function register({ full_name, email, password }) {
    await api.post('/auth/register', { full_name, email, password })
    return login(email, password)
  }

  async function logout() {
    const refreshToken = sessionStorage.getItem('ccs.refresh')
    try {
      if (refreshToken) await api.post('/auth/logout', { refresh_token: refreshToken })
    } finally {
      clearTokens()
      setUser(null)
    }
  }

  const value = useMemo(
    () => ({ user, login, register, logout, checkingSession }),
    [user, checkingSession],
  )
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth() {
  const context = useContext(AuthContext)
  if (!context) throw new Error('useAuth must be used inside AuthProvider')
  return context
}
