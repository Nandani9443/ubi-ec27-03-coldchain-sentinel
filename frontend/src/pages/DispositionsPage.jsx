import { useEffect, useState } from 'react'
import { Activity, BookOpenCheck, Check, ClipboardCheck, FileText, ShieldAlert } from 'lucide-react'
import { useSearchParams } from 'react-router-dom'
import { ErrorState, LoadingState, apiErrorMessage } from '../components/AsyncState'
import PageHeader from '../components/PageHeader'
import StatusBadge from '../components/StatusBadge'
import { useAuth } from '../contexts/AuthContext'
import { createRecommendation, decideDisposition, getDispositionAgentTrace } from '../services/shipments'

function formatJsonSummary(value) {
  if (!value || (typeof value === 'object' && Object.keys(value).length === 0)) return '—'
  try {
    return JSON.stringify(value)
  } catch {
    return String(value)
  }
}

export default function DispositionsPage() {
  const [params] = useSearchParams()
  const { user } = useAuth()
  const [shipmentId, setShipmentId] = useState(params.get('shipment_id') || '')
  const [disposition, setDisposition] = useState(null)
  const [approval, setApproval] = useState(null)
  const [trace, setTrace] = useState(null)
  const [traceLoading, setTraceLoading] = useState(false)
  const [traceError, setTraceError] = useState('')
  const [finalAction, setFinalAction] = useState('RELEASE')
  const [comments, setComments] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  useEffect(() => {
    if (params.get('shipment_id')) setShipmentId(params.get('shipment_id'))
  }, [params])

  const canApprove = user?.role === 'APPROVER'
  const finalized = disposition && disposition.status !== 'PENDING'

  async function loadAgentTrace(dispositionId) {
    if (!canApprove || !dispositionId) return
    setTraceLoading(true)
    setTraceError('')
    try {
      const { data } = await getDispositionAgentTrace(dispositionId)
      setTrace(data)
    } catch (requestError) {
      setTrace(null)
      setTraceError(apiErrorMessage(requestError))
    } finally {
      setTraceLoading(false)
    }
  }

  async function recommend(event) {
    event.preventDefault()
    const normalizedShipmentId = shipmentId.trim()
    if (busy || !normalizedShipmentId) return
    setBusy(true)
    setError('')
    setNotice('')
    setApproval(null)
    setDisposition(null)
    setTrace(null)
    setTraceError('')
    try {
      const response = await createRecommendation(normalizedShipmentId)
      const data = response.data
      setDisposition(data)
      if (['RELEASE', 'QUARANTINE', 'REJECT'].includes(data.recommended_action)) {
        setFinalAction(data.recommended_action)
      }
      if (response.status === 200 && data.status === 'PENDING') {
        setNotice('Existing pending disposition draft loaded. QA approval is required.')
      } else if (data.status === 'PENDING') {
        setNotice('Agent recommendation draft created. QA approval is required before finalization.')
      } else {
        setNotice('Disposition recommendation request completed.')
      }
      if (canApprove) {
        await loadAgentTrace(data.disposition_id)
      }
    } catch (requestError) {
      const timedOut = ['ECONNABORTED', 'ETIMEDOUT'].includes(requestError?.code)
      setError(
        timedOut
          ? 'The disposition agent is taking longer than expected. Please try again in a moment.'
          : apiErrorMessage(requestError),
      )
    } finally {
      setBusy(false)
    }
  }

  async function decide(decision) {
    if (!disposition || busy) return
    setBusy(true)
    setError('')
    setNotice('')
    const payload = { decision, comments: comments || undefined }
    if (decision === 'APPROVE') payload.final_action = finalAction
    try {
      const { data } = await decideDisposition(disposition.disposition_id, payload)
      setDisposition(data.disposition)
      setApproval(data.approval)
      setNotice(decision === 'APPROVE' ? 'Approval recorded.' : 'Recommendation rejected and recorded.')
    } catch (requestError) {
      setError(apiErrorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  const evidenceQuotes = trace?.recommendation?.evidence_quotes || []
  const citations = trace?.recommendation?.citations || []
  const toolCalls = trace?.tool_calls || []

  return (
    <>
      <PageHeader
        eyebrow="Human QA workflow"
        title="Disposition review"
        description="Run the evidence-grounded Disposition Agent on persisted Gold results, inspect the audit trace, and record a QA approver decision."
      />
      <div className="mb-6 flex gap-3 rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm leading-6 text-amber-950">
        <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0" />
        <p>
          <strong>Project assumption:</strong> PASS → RELEASE and FAIL/NOT_EVALUATED → QUARANTINE is a provisional mapping, not validated pharmaceutical SOP guidance. The agent only prepares pending drafts; human QA approval is mandatory.
        </p>
      </div>

      <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_minmax(360px,.85fr)]">
        <section className="panel">
          <div className="panel-heading">
            <div>
              <h2 className="panel-title">Agent recommendation draft</h2>
              <p className="panel-subtitle">
                Calls the Disposition Agent against persisted Gold metrics, product limits, and SOP evidence.
              </p>
            </div>
            <FileText className="text-ocean-700" size={20} />
          </div>

          <form className="space-y-4" onSubmit={recommend}>
            <label className="field-label">
              Shipment ID
              <input
                className="field-input"
                required
                maxLength={32}
                value={shipmentId}
                disabled={busy}
                onChange={(event) => setShipmentId(event.target.value)}
                placeholder="e.g. SHP-00001"
              />
            </label>
            <button className="button-primary" type="submit" disabled={busy || !shipmentId.trim()}>
              {busy ? 'Running agent…' : 'Generate or open pending draft'}
              <ClipboardCheck size={17} />
            </button>
          </form>

          {busy && !disposition && (
            <div className="mt-4">
              <LoadingState label="Collecting Gold metrics, product limits, and SOP evidence" />
            </div>
          )}
          {error && <div className="mt-4"><ErrorState message={error} /></div>}
          {notice && (
            <p className="mt-4 rounded-lg bg-teal-50 p-3 text-sm text-teal-900" role="status">
              {notice}
            </p>
          )}

          {disposition && (
            <div className="mt-6 rounded-xl border border-slate-200 bg-slate-50 p-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <p className="text-xs uppercase tracking-wide text-slate-400">
                    Disposition #{disposition.disposition_id}
                  </p>
                  <h3 className="mt-1 text-lg font-bold text-navy-950">{disposition.shipment_id}</h3>
                </div>
                <StatusBadge status={disposition.status} />
              </div>
              <div className="mt-4 grid gap-3 sm:grid-cols-2">
                <div className="rounded-lg bg-white p-3">
                  <p className="metric-label">Recommended disposition</p>
                  <strong className="mt-1 block text-lg text-navy-950">
                    {disposition.recommended_action}
                  </strong>
                </div>
                <div className="rounded-lg bg-white p-3">
                  <p className="metric-label">Created</p>
                  <strong className="mt-1 block text-sm text-navy-950">
                    {new Date(disposition.created_at).toLocaleString()}
                  </strong>
                </div>
              </div>
              <div className="mt-3 rounded-lg bg-white p-3">
                <p className="metric-label">Agent reasoning</p>
                <p className="mt-1 text-sm leading-6 text-slate-700">{disposition.reasoning}</p>
              </div>
            </div>
          )}
        </section>

        <section className="panel">
          <div className="panel-heading">
            <div>
              <h2 className="panel-title">QA decision</h2>
              <p className="panel-subtitle">Approval controls are restricted by the authenticated backend role.</p>
            </div>
            <span className="rounded-lg bg-teal-50 p-2 text-teal-800"><Check size={18} /></span>
          </div>
          {!canApprove ? (
            <div className="rounded-xl border border-slate-200 bg-slate-50 p-4 text-sm leading-6 text-slate-600">
              Approval and rejection actions are visible only to users with the <strong>APPROVER</strong> role. Your current role is {user?.role?.replaceAll('_', ' ') || 'STANDARD USER'}.
            </div>
          ) : !disposition ? (
            <div className="rounded-xl border border-dashed border-slate-300 p-5 text-sm leading-6 text-slate-500">
              Load a pending recommendation to review its evidence and record a decision.
            </div>
          ) : finalized ? (
            <div className="rounded-xl border border-teal-200 bg-teal-50 p-4 text-sm text-teal-900">
              This disposition is finalized as <strong>{disposition.status}</strong>.
              {approval && (
                <div className="mt-2">
                  Decision: {approval.decision}
                  {approval.final_action ? ` · ${approval.final_action}` : ''}
                </div>
              )}
            </div>
          ) : (
            <div className="space-y-4">
              <label className="field-label">
                Final action if approved
                <select
                  className="field-input"
                  value={finalAction}
                  disabled={busy}
                  onChange={(event) => setFinalAction(event.target.value)}
                >
                  <option value="RELEASE">Release</option>
                  <option value="QUARANTINE">Quarantine</option>
                  <option value="REJECT">Reject shipment</option>
                </select>
                <span className="text-xs font-normal text-slate-400">
                  The approver selects the action; it is not inferred from the draft.
                </span>
              </label>
              <label className="field-label">
                QA comments
                <textarea
                  className="field-input min-h-24 resize-y"
                  maxLength={4000}
                  value={comments}
                  disabled={busy}
                  onChange={(event) => setComments(event.target.value)}
                  placeholder="Record review notes or override rationale"
                />
              </label>
              <div className="flex flex-col gap-2 sm:flex-row">
                <button className="button-primary flex-1" disabled={busy} onClick={() => decide('APPROVE')}>
                  Approve with selected action
                </button>
                <button className="button-danger flex-1" disabled={busy} onClick={() => decide('REJECT')}>
                  Reject recommendation
                </button>
              </div>
            </div>
          )}
        </section>
      </div>

      {disposition && (
        <section className="panel mt-6">
          <div className="panel-heading">
            <div>
              <h2 className="panel-title">Evidence citations &amp; agent audit trace (AC-13)</h2>
              <p className="panel-subtitle">
                Sanitized tool execution sequence, selected SOP/stability passages, and draft metadata recorded in the audit log.
              </p>
            </div>
            <Activity className="text-ocean-700" size={20} />
          </div>

          {!canApprove ? (
            <div className="rounded-xl border border-slate-200 bg-slate-50 p-4 text-sm text-slate-600">
              Detailed AC-13 tool-call audit traces are restricted to authorized <strong>APPROVER</strong> users. Summary reasoning and evidence context appear in the draft card above.
            </div>
          ) : traceLoading ? (
            <LoadingState label="Loading persisted agent audit trace" />
          ) : traceError ? (
            <ErrorState message={traceError} onRetry={() => void loadAgentTrace(disposition.disposition_id)} />
          ) : !trace || !trace.available ? (
            <div className="rounded-xl border border-dashed border-slate-300 bg-slate-50 p-4 text-sm text-slate-600">
              No agent audit trace is attached to disposition #{disposition.disposition_id}. This draft may have been created before agent tracing was enabled or via the deterministic endpoint.
            </div>
          ) : (
            <div className="space-y-6">
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                <div className="rounded-xl border border-slate-200 bg-slate-50 p-3">
                  <p className="metric-label">Run ID</p>
                  <strong className="mt-1 block break-all text-xs text-navy-950">
                    {trace.run_id || '—'}
                  </strong>
                </div>
                <div className="rounded-xl border border-slate-200 bg-slate-50 p-3">
                  <p className="metric-label">Gold status</p>
                  <strong className="mt-1 block text-sm text-navy-950">
                    {trace.recommendation?.gold_status || '—'}
                  </strong>
                </div>
                <div className="rounded-xl border border-slate-200 bg-slate-50 p-3">
                  <p className="metric-label">Final recommendation</p>
                  <strong className="mt-1 block text-sm text-navy-950">
                    {trace.recommendation?.proposed_action || disposition.recommended_action}
                  </strong>
                </div>
                <div className="rounded-xl border border-slate-200 bg-slate-50 p-3">
                  <p className="metric-label">Draft validation</p>
                  <strong className="mt-1 block text-sm text-navy-950">
                    {trace.validation?.response_valid ? 'Validated' : 'Recorded'}
                  </strong>
                </div>
              </div>

              {trace.recommendation?.evidence_interpretation && (
                <div className="rounded-xl border border-slate-200 bg-slate-50 p-4">
                  <p className="metric-label">Evidence interpretation</p>
                  <p className="mt-1 text-sm leading-6 text-slate-700">
                    {trace.recommendation.evidence_interpretation}
                  </p>
                </div>
              )}

              <div>
                <div className="mb-3 flex items-center gap-2">
                  <BookOpenCheck className="text-ocean-700" size={18} />
                  <h3 className="text-sm font-bold text-navy-950">
                    Supporting evidence &amp; citations ({evidenceQuotes.length || citations.length})
                  </h3>
                </div>
                {evidenceQuotes.length > 0 ? (
                  <div className="grid gap-3 md:grid-cols-2">
                    {evidenceQuotes.map((item, idx) => (
                      <article
                        key={`${item.citation_id}-${item.candidate_index ?? idx}`}
                        className="rounded-xl border border-slate-200 bg-white p-3.5"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="text-xs font-bold text-navy-950">
                            [{item.citation_id}] {item.source_name || item.source_path || 'SOP source'}
                          </span>
                          {item.candidate_index !== null && item.candidate_index !== undefined && (
                            <span className="rounded bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-600">
                              Candidate #{item.candidate_index}
                            </span>
                          )}
                        </div>
                        {item.source_path && (
                          <p className="mt-1 break-all text-[11px] text-slate-500">{item.source_path}</p>
                        )}
                        {item.section_title && (
                          <p className="mt-0.5 text-[11px] font-medium text-teal-800">{item.section_title}</p>
                        )}
                        <blockquote className="mt-2 border-l-2 border-ocean-500 pl-3 text-xs leading-5 text-slate-700">
                          {item.quote}
                        </blockquote>
                      </article>
                    ))}
                  </div>
                ) : citations.length > 0 ? (
                  <div className="grid gap-3 md:grid-cols-2">
                    {citations.map((citation) => (
                      <article key={citation.citation_id} className="rounded-xl border border-slate-200 bg-white p-3.5">
                        <p className="text-xs font-bold text-navy-950">
                          [{citation.citation_id}] {citation.source_name || citation.source_path}
                        </p>
                        {citation.source_path && (
                          <p className="mt-1 break-all text-[11px] text-slate-500">{citation.source_path}</p>
                        )}
                        {citation.section_title && (
                          <p className="mt-0.5 text-[11px] font-medium text-teal-800">{citation.section_title}</p>
                        )}
                      </article>
                    ))}
                  </div>
                ) : (
                  <div className="rounded-xl border border-dashed border-slate-300 bg-slate-50 p-4 text-xs text-slate-500">
                    No supporting SOP/stability citations were recorded in this trace.
                  </div>
                )}
              </div>

              <div>
                <h3 className="mb-3 text-sm font-bold text-navy-950">
                  Ordered tool calls ({toolCalls.length})
                </h3>
                {toolCalls.length > 0 ? (
                  <div className="table-scroll rounded-xl border border-slate-200">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>#</th>
                          <th>Tool</th>
                          <th>Status</th>
                          <th>Sanitized inputs</th>
                          <th>Sanitized output / error</th>
                        </tr>
                      </thead>
                      <tbody>
                        {toolCalls.map((call) => (
                          <tr key={call.sequence_number}>
                            <td className="font-semibold text-navy-950">{call.sequence_number}</td>
                            <td className="font-mono text-xs text-navy-950">{call.tool}</td>
                            <td>
                              <StatusBadge
                                status={
                                  call.status === 'success'
                                    ? 'PASS'
                                    : call.status === 'error' || call.status === 'rejected'
                                      ? 'FAIL'
                                      : 'WARN'
                                }
                              />
                            </td>
                            <td className="max-w-xs break-all font-mono text-[11px] text-slate-600">
                              {formatJsonSummary(call.arguments)}
                            </td>
                            <td className="max-w-sm break-all font-mono text-[11px] text-slate-600">
                              {formatJsonSummary(call.error || call.output)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <div className="rounded-xl border border-dashed border-slate-300 bg-slate-50 p-4 text-xs text-slate-500">
                    No tool calls were recorded in this trace.
                  </div>
                )}
              </div>
            </div>
          )}
        </section>
      )}
    </>
  )
}
