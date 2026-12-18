import { lazy, Suspense } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import AppLayout from './components/AppLayout'
import { LoadingState } from './components/AsyncState'
import { useAuth } from './contexts/AuthContext'

const AssistantPage = lazy(() => import('./pages/AssistantPage'))
const DashboardPage = lazy(() => import('./pages/DashboardPage'))
const DispositionsPage = lazy(() => import('./pages/DispositionsPage'))
const LoginPage = lazy(() => import('./pages/LoginPage'))
const ShipmentDetailPage = lazy(() => import('./pages/ShipmentDetailPage'))
const ShipmentsPage = lazy(() => import('./pages/ShipmentsPage'))
const UploadPage = lazy(() => import('./pages/UploadPage'))

function ProtectedApp() {
  const { user, checkingSession } = useAuth()
  if (checkingSession) return <div className="grid min-h-screen place-items-center bg-canvas"><LoadingState label="Checking session" /></div>
  if (!user) return <Navigate to="/login" replace />
  return <AppLayout />
}

export default function App() {
  return (
    <Suspense fallback={<div className="grid min-h-screen place-items-center bg-canvas"><LoadingState label="Opening workspace" /></div>}>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route element={<ProtectedApp />}>
          <Route index element={<DashboardPage />} />
          <Route path="shipments" element={<ShipmentsPage />} />
          <Route path="shipments/:shipmentId" element={<ShipmentDetailPage />} />
          <Route path="dispositions" element={<DispositionsPage />} />
          <Route path="assistant" element={<AssistantPage />} />
          <Route path="uploads" element={<UploadPage />} />
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </Suspense>
  )
}
