import { useEffect, useState } from 'react'
import { Check, ClipboardCheck, FileText, ShieldAlert } from 'lucide-react'
import { useSearchParams } from 'react-router-dom'
import { ErrorState, apiErrorMessage } from '../components/AsyncState'
import PageHeader from '../components/PageHeader'
import StatusBadge from '../components/StatusBadge'
import { useAuth } from '../contexts/AuthContext'
import api from '../services/api'

export default function DispositionsPage() {
  const [params] = useSearchParams()
  const { user } = useAuth()
  const [shipmentId, setShipmentId] = useState(params.get('shipment_id') || '')
  const [disposition, setDisposition] = useState(null)
  const [approval, setApproval] = useState(null)
  const [finalAction, setFinalAction] = useState('RELEASE')
  const [comments, setComments] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  useEffect(() => { if (params.get('shipment_id')) setShipmentId(params.get('shipment_id')) }, [params])

  async function recommend(event) {
    event.preventDefault(); setBusy(true); setError(''); setNotice(''); setApproval(null); setDisposition(null)
    try {
      const { data } = await api.post(`/dispositions/${encodeURIComponent(shipmentId.trim())}/recommend`)
      setDisposition(data)
      setNotice(data.status === 'PENDING' ? 'Draft loaded from the persisted Gold result. QA approval is required.' : 'Recommendation request completed.')
    } catch (requestError) { setError(apiErrorMessage(requestError)) }
    finally { setBusy(false) }
  }

  async function decide(decision) {
    if (!disposition) return
    setBusy(true); setError(''); setNotice('')
    const payload = { decision, comments: comments || undefined }
    if (decision === 'APPROVE') payload.final_action = finalAction
    try {
      const { data } = await api.post(`/dispositions/${disposition.disposition_id}/approve`, payload)
      setDisposition(data.disposition); setApproval(data.approval)
      setNotice(decision === 'APPROVE' ? 'Approval recorded.' : 'Recommendation rejected and recorded.')
    } catch (requestError) { setError(apiErrorMessage(requestError)) }
    finally { setBusy(false) }
  }

  const canApprove = user?.role === 'APPROVER'
  const finalized = disposition && disposition.status !== 'PENDING'
  return (
    <>
      <PageHeader eyebrow="Human QA workflow" title="Disposition review" description="Create a deterministic draft from persisted Gold results, then record an approver’s decision through the backend." />
      <div className="mb-6 flex gap-3 rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm leading-6 text-amber-950"><ShieldAlert className="mt-0.5 h-5 w-5 shrink-0" /><p><strong>Project assumption:</strong> PASS → RELEASE and FAIL/NOT_EVALUATED → QUARANTINE is a provisional mapping, not validated pharmaceutical SOP guidance. Human QA approval is mandatory.</p></div>
      <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_minmax(360px,.85fr)]">
        <section className="panel">
          <div className="panel-heading"><div><h2 className="panel-title">Recommendation draft</h2><p className="panel-subtitle">The backend reads the existing Gold summary and never recalculates it here.</p></div><FileText className="text-ocean-700" size={20} /></div>
          <form className="space-y-4" onSubmit={recommend}>
            <label className="field-label">Shipment ID<input className="field-input" required maxLength={32} value={shipmentId} onChange={(event) => setShipmentId(event.target.value)} placeholder="e.g. SHP-00001" /></label>
            <button className="button-primary" disabled={busy || !shipmentId.trim()}>{busy ? 'Working…' : 'Create or open pending draft'}<ClipboardCheck size={17} /></button>
          </form>
          {error && <div className="mt-4"><ErrorState message={error} /></div>}
          {notice && <p className="mt-4 rounded-lg bg-teal-50 p-3 text-sm text-teal-900" role="status">{notice}</p>}
          {disposition && <div className="mt-6 rounded-xl border border-slate-200 bg-slate-50 p-4">
            <div className="flex flex-wrap items-center justify-between gap-3"><div><p className="text-xs uppercase tracking-wide text-slate-400">Disposition #{disposition.disposition_id}</p><h3 className="mt-1 text-lg font-bold text-navy-950">{disposition.shipment_id}</h3></div><StatusBadge status={disposition.status} /></div>
            <div className="mt-4 grid gap-3 sm:grid-cols-2"><div className="rounded-lg bg-white p-3"><p className="metric-label">Recommended action</p><strong className="mt-1 block text-lg text-navy-950">{disposition.recommended_action}</strong></div><div className="rounded-lg bg-white p-3"><p className="metric-label">Created</p><strong className="mt-1 block text-sm text-navy-950">{new Date(disposition.created_at).toLocaleString()}</strong></div></div>
            <p className="mt-3 text-sm leading-6 text-slate-600">{disposition.reasoning}</p>
          </div>}
        </section>
        <section className="panel">
          <div className="panel-heading"><div><h2 className="panel-title">QA decision</h2><p className="panel-subtitle">Approval controls are restricted by the authenticated backend role.</p></div><span className="rounded-lg bg-teal-50 p-2 text-teal-800"><Check size={18} /></span></div>
          {!canApprove ? <div className="rounded-xl border border-slate-200 bg-slate-50 p-4 text-sm leading-6 text-slate-600">Approval and rejection actions are visible only to users with the <strong>APPROVER</strong> role. Your current role is {user?.role?.replaceAll('_', ' ')}.</div> : !disposition ? <div className="rounded-xl border border-dashed border-slate-300 p-5 text-sm leading-6 text-slate-500">Load a pending recommendation to review its evidence and record a decision.</div> : finalized ? <div className="rounded-xl border border-teal-200 bg-teal-50 p-4 text-sm text-teal-900">This disposition is finalized as <strong>{disposition.status}</strong>.{approval && <div className="mt-2">Decision: {approval.decision}{approval.final_action ? ` · ${approval.final_action}` : ''}</div>}</div> : (
            <div className="space-y-4">
              <label className="field-label">Final action if approved<select className="field-input" value={finalAction} onChange={(event) => setFinalAction(event.target.value)}><option value="RELEASE">Release</option><option value="QUARANTINE">Quarantine</option><option value="REJECT">Reject shipment</option></select><span className="text-xs font-normal text-slate-400">The approver selects the action; it is not inferred from the draft.</span></label>
              <label className="field-label">QA comments<textarea className="field-input min-h-24 resize-y" maxLength={4000} value={comments} onChange={(event) => setComments(event.target.value)} placeholder="Record review notes or override rationale" /></label>
              <div className="flex flex-col gap-2 sm:flex-row"><button className="button-primary flex-1" disabled={busy} onClick={() => decide('APPROVE')}>Approve with selected action</button><button className="button-danger flex-1" disabled={busy} onClick={() => decide('REJECT')}>Reject recommendation</button></div>
            </div>
          )}
        </section>
      </div>
    </>
  )
}
