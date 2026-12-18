import { AlertCircle, LoaderCircle, PackageOpen } from 'lucide-react'

export function LoadingState({ label = 'Loading data' }) {
  return (
    <div className="state-panel" role="status" aria-live="polite">
      <LoaderCircle className="h-6 w-6 animate-spin text-ocean-600" aria-hidden="true" />
      <span>{label}…</span>
    </div>
  )
}

export function EmptyState({ title = 'Nothing to show yet', detail, icon: Icon = PackageOpen }) {
  return (
    <div className="state-panel flex-col text-center">
      <Icon className="mb-2 h-7 w-7 text-slate-400" aria-hidden="true" />
      <strong className="text-slate-800">{title}</strong>
      {detail && <p className="max-w-lg text-sm text-slate-500">{detail}</p>}
    </div>
  )
}

export function ErrorState({ message = 'We could not load this information.', onRetry }) {
  return (
    <div className="state-panel border-rose-200 bg-rose-50" role="alert">
      <AlertCircle className="h-6 w-6 shrink-0 text-rose-600" aria-hidden="true" />
      <div className="min-w-0 flex-1">
        <strong className="text-rose-900">Unable to load data</strong>
        <p className="break-words text-sm text-rose-800">{message}</p>
      </div>
      {onRetry && <button className="button-secondary" onClick={onRetry}>Retry</button>}
    </div>
  )
}

export function apiErrorMessage(error) {
  const detail = error?.response?.data?.detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) return detail.map((item) => item.msg).join(', ')
  return error?.message || 'The API is unavailable. Check the backend connection and try again.'
}
