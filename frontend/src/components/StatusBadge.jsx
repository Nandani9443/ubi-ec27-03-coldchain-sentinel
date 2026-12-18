const styles = {
  PASS: 'status-green',
  APPROVED: 'status-green',
  FAIL: 'status-red',
  REJECTED: 'status-red',
  NOT_EVALUATED: 'status-slate',
  PENDING: 'status-amber',
  GAP_AFFECTED: 'status-amber',
  INCOMPLETE: 'status-amber',
  WARN: 'status-amber',
}

export default function StatusBadge({ status }) {
  const label = status || 'UNKNOWN'
  return <span className={`status-badge ${styles[label] || 'status-slate'}`} role="status">{label.replaceAll('_', ' ')}</span>
}
