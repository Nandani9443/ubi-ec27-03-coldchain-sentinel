import { useCallback, useEffect, useState } from 'react'
import { ArrowLeft, ArrowUpRight, ClipboardList, Thermometer } from 'lucide-react'
import { Link, useParams } from 'react-router-dom'
import { EmptyState, ErrorState, LoadingState, apiErrorMessage } from '../components/AsyncState'
import PageHeader from '../components/PageHeader'
import StatusBadge from '../components/StatusBadge'
import TemperatureTimeline from '../components/TemperatureTimeline'
import api from '../services/api'

const fmt = (value, suffix = '') => value == null ? '—' : `${value}${suffix}`

export default function ShipmentDetailPage() {
  const { shipmentId } = useParams()
  const [shipment, setShipment] = useState(null)
  const [excursions, setExcursions] = useState([])
  const [summary, setSummary] = useState(null)
  const [readings, setReadings] = useState([])
  const [summaryMissing, setSummaryMissing] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const load = useCallback(async () => {
    setLoading(true); setError(''); setSummaryMissing(false)
    try {
      const shipmentResponse = await api.get(`/shipments/${encodeURIComponent(shipmentId)}`)
      setShipment(shipmentResponse.data)
      const [excursionResult, summaryResult, readingResult] = await Promise.allSettled([
        api.get(`/shipments/${encodeURIComponent(shipmentId)}/excursions`),
        api.get(`/shipments/${encodeURIComponent(shipmentId)}/summary`),
        api.get(`/shipments/${encodeURIComponent(shipmentId)}/readings`, { params: { skip: 0, limit: 5000 } }),
      ])
      if (excursionResult.status === 'fulfilled') setExcursions(excursionResult.value.data)
      else if (excursionResult.reason?.response?.status === 404) setExcursions([])
      else throw excursionResult.reason
      if (summaryResult.status === 'fulfilled') setSummary(summaryResult.value.data)
      else if (summaryResult.reason?.response?.status === 404) { setSummary(null); setSummaryMissing(true) }
      else throw summaryResult.reason
      if (readingResult.status === 'fulfilled') setReadings(readingResult.value.data.items)
      else throw readingResult.reason
    } catch (requestError) {
      setError(apiErrorMessage(requestError)); setShipment(null)
    } finally { setLoading(false) }
  }, [shipmentId])
  useEffect(() => { load() }, [load])

  if (loading) return <LoadingState label="Loading shipment evidence" />
  if (error) return <ErrorState message={error} onRetry={load} />
  if (!shipment) return <EmptyState title="Shipment not found" detail={`No shipment record is available for ${shipmentId}.`} />

  return (
    <>
      <Link to="/shipments" className="mb-5 inline-flex items-center gap-2 text-sm font-semibold text-slate-500 hover:text-ocean-700"><ArrowLeft size={16} /> Back to shipments</Link>
      <PageHeader eyebrow={`Shipment · ${shipment.shipment_id}`} title={`${shipment.origin} → ${shipment.destination}`} description={`${shipment.product?.product_name || `Product ${shipment.product_id}`} · ${shipment.lane} · ${shipment.carrier}`} action={<Link className="button-secondary" to={`/dispositions?shipment_id=${encodeURIComponent(shipment.shipment_id)}`}><ClipboardList size={16} /> Review disposition</Link>} />
      <section className="mb-6 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <div className="metric-card"><p className="metric-label">Logger</p><strong className="metric-value text-lg">{shipment.logger_id}</strong><p className="metric-note">Product ID {shipment.product_id}</p></div>
        <div className="metric-card"><p className="metric-label">Dispatch</p><strong className="metric-value text-base">{new Date(shipment.dispatch_time).toLocaleString()}</strong><p className="metric-note">Shipment start time</p></div>
        <div className="metric-card"><p className="metric-label">Delivery</p><strong className="metric-value text-base">{shipment.delivery_time ? new Date(shipment.delivery_time).toLocaleString() : 'In transit'}</strong><p className="metric-note">Shipment end time</p></div>
        <div className="metric-card"><p className="metric-label">Product rule</p><div className="mt-2">{summary ? <StatusBadge status={summary.product_rule_status} /> : <span className="status-badge status-slate">NOT PROVIDED</span>}</div><p className="metric-note">{summary ? 'Persisted Gold result' : 'Gold summary unavailable'}</p></div>
      </section>
      <section className="panel mb-6">
        <div className="panel-heading"><div><h2 className="panel-title">Temperature timeline</h2><p className="panel-subtitle">Product limits are based on the shipment’s product record</p></div><span className="rounded-lg bg-slate-100 p-2 text-slate-500"><Thermometer size={18} /></span></div>
        <TemperatureTimeline readings={readings.map((reading) => ({ time: new Date(reading.recorded_at).toLocaleString(), temperature_celsius: Number(reading.temperature_celsius) }))} min={shipment.product?.min_temperature_c} max={shipment.product?.max_temperature_c} />
      </section>
      <section className="mb-6 grid gap-4 sm:grid-cols-2 xl:grid-cols-4" aria-label="Shipment Gold summary metrics">
        {[
          ['Readings', summary?.total_readings],
          ['Excursion episodes', summary?.excursion_count],
          ['Time out of range', fmt(summary?.total_time_out_of_range_minutes, ' min')],
          ['Peak temperature', fmt(summary?.peak_temperature_c, '°C')],
          ['Mean kinetic temperature', fmt(summary?.mkt_celsius, '°C')],
        ].map(([label, value]) => <div className="metric-card" key={label}><p className="metric-label">{label}</p><strong className="metric-value">{value ?? '—'}</strong><p className="metric-note">Persisted Gold summary</p></div>)}
      </section>
      {summaryMissing && <div className="mb-6"><EmptyState title="Gold summary is not available" detail="This shipment has no persisted Gold summary yet. Metrics are not recalculated by the frontend." /></div>}
      <section className="panel">
        <div className="panel-heading"><div><h2 className="panel-title">Excursion episodes</h2><p className="panel-subtitle">Persisted continuous out-of-range episodes</p></div><span className="text-sm text-slate-500">{excursions.length} episodes</span></div>
        {excursions.length === 0 ? <EmptyState title="No persisted episodes" detail="The API returned no Gold excursions for this shipment." /> : <div className="table-scroll"><table className="data-table"><thead><tr><th>Episode</th><th>Start</th><th>End</th><th>Duration</th><th>Observed range</th><th>Status</th><th>Type</th></tr></thead><tbody>{excursions.map((episode) => <tr key={episode.excursion_id}><td>#{episode.excursion_id}</td><td>{new Date(episode.start_time).toLocaleString()}</td><td>{episode.end_time ? new Date(episode.end_time).toLocaleString() : 'Not recorded'}</td><td>{fmt(episode.duration_minutes, ' min')}</td><td>{episode.min_temperature_c}°C – {episode.max_temperature_c}°C</td><td><StatusBadge status={episode.episode_status} /></td><td><span className="inline-flex items-center gap-1">{episode.excursion_type}<ArrowUpRight size={13} /></span></td></tr>)}</tbody></table></div>}
      </section>
    </>
  )
}
