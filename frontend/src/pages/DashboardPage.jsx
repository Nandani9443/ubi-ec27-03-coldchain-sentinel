import { useCallback, useEffect, useState } from 'react'
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { ArrowRight, Boxes, CircleCheck, Clock3, Thermometer, Upload } from 'lucide-react'
import { Link } from 'react-router-dom'
import { EmptyState, ErrorState, LoadingState, apiErrorMessage } from '../components/AsyncState'
import PageHeader from '../components/PageHeader'
import api from '../services/api'

const dateTime = (value) => value ? new Date(value).toLocaleString() : '—'

export default function DashboardPage() {
  const [state, setState] = useState({ loading: true, error: '', shipments: [], stats: null })
  const load = useCallback(async () => {
    setState((old) => ({ ...old, loading: true, error: '' }))
    try {
      const [summaryResponse, shipmentResponse] = await Promise.all([
        api.get('/dashboard/summary'),
        api.get('/shipments', { params: { skip: 0, limit: 8 } }),
      ])
      setState({ loading: false, error: '', stats: summaryResponse.data, shipments: shipmentResponse.data })
    } catch (error) {
      setState((old) => ({ ...old, loading: false, error: apiErrorMessage(error) }))
    }
  }, [])
  useEffect(() => { load() }, [load])

  const stats = state.stats
  const chartRows = (stats?.by_product || []).map((row) => ({
    product: row.product_name,
    PASS: row.pass_count,
    FAIL: row.fail_count,
    NOT_EVALUATED: row.not_evaluated_count,
  }))

  return (
    <>
      <PageHeader eyebrow="Monitoring" title="Shipment overview" description="Fleet-wide shipment and persisted Gold status counts, with recent shipment records." action={<Link to="/uploads" className="button-primary"><Upload size={16} /> Upload logger file</Link>} />
      {state.loading ? <LoadingState label="Loading dashboard statistics" /> : state.error ? <ErrorState message={state.error} onRetry={load} /> : !stats || stats.total_shipments === 0 ? <EmptyState title="No shipment data" detail="Shipment statistics will appear when records are available." /> : <>
        <section className="mb-6 grid gap-4 sm:grid-cols-2 xl:grid-cols-5" aria-label="Shipment monitoring summary">
          <div className="metric-card"><span className="metric-icon bg-blue-50 text-blue-700"><Boxes size={19} /></span><p className="metric-label">Total shipments</p><strong className="metric-value">{stats.total_shipments}</strong><p className="metric-note">Complete database</p></div>
          <div className="metric-card"><span className="metric-icon bg-emerald-50 text-emerald-700"><CircleCheck size={19} /></span><p className="metric-label">PASS</p><strong className="metric-value">{stats.status_counts.PASS}</strong><p className="metric-note">Persisted product-rule status</p></div>
          <div className="metric-card"><span className="metric-icon bg-rose-50 text-rose-700"><Thermometer size={19} /></span><p className="metric-label">FAIL</p><strong className="metric-value">{stats.status_counts.FAIL}</strong><p className="metric-note">Persisted product-rule status</p></div>
          <div className="metric-card"><span className="metric-icon bg-amber-50 text-amber-700"><Clock3 size={19} /></span><p className="metric-label">NOT EVALUATED</p><strong className="metric-value">{stats.status_counts.NOT_EVALUATED}</strong><p className="metric-note">Includes shipments without a Gold summary</p></div>
          <div className="metric-card"><span className="metric-icon bg-teal-50 text-teal-700"><Thermometer size={19} /></span><p className="metric-label">With excursions</p><strong className="metric-value">{stats.shipments_with_excursions}</strong><p className="metric-note">Distinct shipments with Gold episodes</p></div>
        </section>
        <section className="panel mb-6">
          <div className="panel-heading"><div><h2 className="panel-title">Product rule status</h2><p className="panel-subtitle">Shipment counts grouped by product across the complete dataset</p></div></div>
          {chartRows.length === 0 ? <EmptyState title="No product statistics" detail="There are no product-linked shipments to chart." /> : <div className="h-[320px] w-full" role="img" aria-label="Shipment product rule status counts by product"><ResponsiveContainer width="100%" height="100%"><BarChart data={chartRows} margin={{ top: 12, right: 16, left: 0, bottom: 36 }}><CartesianGrid strokeDasharray="3 3" /><XAxis dataKey="product" angle={-18} textAnchor="end" interval={0} height={58} tick={{ fontSize: 11 }} /><YAxis allowDecimals={false} /><Tooltip /><Legend /><Bar dataKey="PASS" stackId="status" fill="#0f9f7a" /><Bar dataKey="FAIL" stackId="status" fill="#dc5261" /><Bar dataKey="NOT_EVALUATED" stackId="status" fill="#e6a23c" /></BarChart></ResponsiveContainer></div>}
        </section>
        <section className="panel">
          <div className="panel-heading"><div><h2 className="panel-title">Recent shipments</h2><p className="panel-subtitle">Latest records returned by the shipment API</p></div><Link className="link-arrow" to="/shipments">View directory <ArrowRight size={15} /></Link></div>
          {state.shipments.length === 0 ? <EmptyState title="No shipments found" detail="When shipments are available from the backend, they will appear here." /> : <div className="table-scroll"><table className="data-table"><thead><tr><th>Shipment</th><th>Route</th><th>Product ID</th><th>Carrier</th><th>Dispatch</th><th><span className="sr-only">Open</span></th></tr></thead><tbody>{state.shipments.map((shipment) => <tr key={shipment.shipment_id}><td><Link className="font-semibold text-navy-900 hover:text-ocean-700" to={`/shipments/${encodeURIComponent(shipment.shipment_id)}`}>{shipment.shipment_id}</Link><span className="block text-xs text-slate-400">Logger {shipment.logger_id}</span></td><td>{shipment.origin} → {shipment.destination}<span className="block text-xs text-slate-400">{shipment.lane}</span></td><td>{shipment.product_id}</td><td>{shipment.carrier}</td><td>{dateTime(shipment.dispatch_time)}</td><td><Link aria-label={`Open ${shipment.shipment_id}`} className="icon-button" to={`/shipments/${encodeURIComponent(shipment.shipment_id)}`}><ArrowRight size={16} /></Link></td></tr>)}</tbody></table></div>}
        </section>
      </>}
    </>
  )
}
