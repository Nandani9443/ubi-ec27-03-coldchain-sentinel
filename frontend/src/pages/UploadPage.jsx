import { useState } from 'react'
import { CheckCircle2, FileUp, ShieldCheck } from 'lucide-react'
import PageHeader from '../components/PageHeader'
import StatusBadge from '../components/StatusBadge'
import api from '../services/api'
import { apiErrorMessage } from '../components/AsyncState'

export default function UploadPage() {
  const [file, setFile] = useState(null)
  const [shipmentId, setShipmentId] = useState('')
  const [supersedes, setSupersedes] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState(null)

  async function submit(event) {
    event.preventDefault(); setError(''); setResult(null); setBusy(true)
    const body = new FormData()
    body.append('file', file)
    body.append('shipment_id', shipmentId.trim())
    if (supersedes.trim()) body.append('supersedes_upload_sha256', supersedes.trim())
    try {
      const { data } = await api.post('/uploads', body)
      setResult(data)
    } catch (requestError) {
      if (requestError.response?.data?.status) setResult(requestError.response.data)
      else setError(apiErrorMessage(requestError))
    } finally { setBusy(false) }
  }

  return (
    <>
      <PageHeader eyebrow="Bronze → Silver → Gold" title="Logger file intake" description="Upload a CSV or JSON logger export for a single shipment. The backend stores original bytes and runs its existing validation and processing workflow." />
      <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_360px]">
        <section className="panel">
          <div className="panel-heading"><div><h2 className="panel-title">Upload logger data</h2><p className="panel-subtitle">CSV and JSON · maximum 10 MiB</p></div><span className="rounded-lg bg-teal-50 p-2 text-teal-800"><FileUp size={19} /></span></div>
          <form className="space-y-5" onSubmit={submit}>
            <label className="field-label">Shipment ID<input className="field-input" required maxLength={32} value={shipmentId} onChange={(event) => setShipmentId(event.target.value)} placeholder="SHP-00001" /><span className="text-xs font-normal text-slate-400">The ID is checked against the shipment and any IDs in the file.</span></label>
            <label className="field-label">Logger file<input className="field-input file:mr-3 file:rounded-md file:border-0 file:bg-ocean-50 file:px-3 file:py-2 file:text-sm file:font-semibold file:text-ocean-800" type="file" accept=".csv,.json,text/csv,application/json" required onChange={(event) => setFile(event.target.files?.[0] || null)} /><span className="text-xs font-normal text-slate-400">Accepted formats: .csv and .json. The original upload is retained unchanged.</span></label>
            <label className="field-label">Superseded upload SHA-256 <span className="font-normal text-slate-400">(optional)</span><input className="field-input font-mono text-xs" maxLength={64} minLength={64} pattern="[a-f0-9]{64}" value={supersedes} onChange={(event) => setSupersedes(event.target.value)} placeholder="64-character digest for a corrected upload" /><span className="text-xs font-normal text-slate-400">Use only when this upload explicitly corrects an earlier failed upload.</span></label>
            {error && <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800" role="alert">{error}</div>}
            <button className="button-primary" disabled={busy || !file || !shipmentId.trim()}>{busy ? 'Uploading and processing…' : 'Upload and process'}<FileUp size={17} /></button>
          </form>
          {result && <div className={`mt-6 rounded-xl border p-4 ${result.status === 'PROCESSING_FAILED' || result.status === 'GOLD_FAILED' ? 'border-amber-200 bg-amber-50' : 'border-emerald-200 bg-emerald-50'}`} role="status">
            <div className="flex flex-wrap items-center gap-2"><CheckCircle2 size={18} className="text-teal-700" /><strong className="text-navy-950">{result.status?.replaceAll('_', ' ')}</strong>{result.product_rule_status && <StatusBadge status={result.product_rule_status} />}</div>
            <p className="mt-2 text-sm leading-6 text-slate-700">{result.message}</p>
            <div className="mt-3 grid gap-2 text-xs text-slate-600 sm:grid-cols-2"><div>Shipment: <strong>{result.shipment_id}</strong></div><div>File: <strong>{result.original_filename} · {result.file_format}</strong></div><div>Silver: <strong>{result.silver_status}</strong></div><div>Gold: <strong>{result.gold_status}</strong></div><div className="sm:col-span-2 break-all font-mono">SHA-256: {result.sha256}</div></div>
          </div>}
        </section>
        <aside className="panel h-fit">
          <div className="flex items-center gap-2 text-sm font-bold text-navy-950"><ShieldCheck size={18} className="text-ocean-700" /> Processing notes</div>
          <ol className="mt-4 space-y-4 text-sm leading-6 text-slate-600"><li><b className="text-navy-900">1. Bronze</b><br />The source bytes are saved with checksum provenance.</li><li><b className="text-navy-900">2. Silver</b><br />Records are validated, normalized, deduplicated and quality-checked.</li><li><b className="text-navy-900">3. Gold</b><br />The affected shipment is recalculated from all persisted readings.</li></ol>
          <div className="mt-5 rounded-lg bg-slate-50 p-3 text-xs leading-5 text-slate-500">An identical file is reported as a duplicate. A different file can contribute new timestamps; existing readings are handled by Silver deduplication.</div>
        </aside>
      </div>
    </>
  )
}
