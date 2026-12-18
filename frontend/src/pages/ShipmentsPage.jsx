import { useCallback, useEffect, useState } from 'react'
import { Search, SlidersHorizontal, X } from 'lucide-react'
import { Link } from 'react-router-dom'
import { EmptyState, ErrorState, LoadingState, apiErrorMessage } from '../components/AsyncState'
import PageHeader from '../components/PageHeader'
import api from '../services/api'

const PAGE_SIZE = 50
const INITIAL_FILTERS = { search: '', status: '', lane: '', carrier: '', product: '', has_excursions: '', excursion_status: '' }

export default function ShipmentsPage() {
  const [skip, setSkip] = useState(0)
  const [page, setPage] = useState({ items: [], total: 0, limit: PAGE_SIZE })
  const [options, setOptions] = useState({ lanes: [], carriers: [], products: [] })
  const [filters, setFilters] = useState(INITIAL_FILTERS)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = useCallback(async (offset = skip) => {
    setLoading(true)
    setError('')
    try {
      const params = Object.fromEntries(Object.entries({
        ...filters,
        product: filters.product || undefined,
        has_excursions: filters.has_excursions === '' ? undefined : filters.has_excursions,
        skip: offset,
        limit: PAGE_SIZE,
        include_metadata: true,
      }).filter(([, value]) => value !== '' && value !== undefined))
      const { data } = await api.get('/shipments', { params })
      setPage(data)
    } catch (requestError) {
      setError(apiErrorMessage(requestError))
      setPage({ items: [], total: 0, limit: PAGE_SIZE })
    } finally {
      setLoading(false)
    }
  }, [filters, skip])

  useEffect(() => {
    const timer = setTimeout(() => load(skip), filters.search ? 250 : 0)
    return () => clearTimeout(timer)
  }, [skip, filters, load])

  useEffect(() => {
    api.get('/shipments/filter-options')
      .then(({ data }) => setOptions(data))
      .catch((requestError) => setError(apiErrorMessage(requestError)))
  }, [])

  function updateFilter(name, value) {
    setSkip(0)
    setFilters((current) => ({ ...current, [name]: value }))
  }

  const start = page.total === 0 ? 0 : skip + 1
  const end = Math.min(skip + page.items.length, page.total)

  return (
    <>
      <PageHeader eyebrow="Directory" title="Shipments" description="Search and filter all shipment records on the server, then page through the matching results." />
      <section className="panel">
        <div className="mb-5 flex items-center gap-2 text-sm font-semibold text-navy-900"><SlidersHorizontal size={17} className="text-ocean-700" /> Search and filters <span className="ml-auto text-xs font-normal text-slate-400">{page.total} matches</span></div>
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          <label className="field-label sm:col-span-2"><span className="sr-only">Search shipment fields</span><span className="relative"><Search size={17} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" /><input className="field-input pl-10" placeholder="Shipment, logger, route or carrier…" value={filters.search} onChange={(event) => updateFilter('search', event.target.value)} /></span></label>
          <label className="field-label"><span className="sr-only">Filter by product</span><select className="field-input" value={filters.product} onChange={(event) => updateFilter('product', event.target.value)}><option value="">All products</option>{options.products.map((product) => <option key={product.product_id} value={product.product_id}>{product.product_name}</option>)}</select></label>
          <label className="field-label"><span className="sr-only">Filter by product rule status</span><select className="field-input" value={filters.status} onChange={(event) => updateFilter('status', event.target.value)}><option value="">All rule statuses</option><option value="PASS">PASS</option><option value="FAIL">FAIL</option><option value="NOT_EVALUATED">NOT EVALUATED</option></select></label>
          <label className="field-label"><span className="sr-only">Filter by lane</span><select className="field-input" value={filters.lane} onChange={(event) => updateFilter('lane', event.target.value)}><option value="">All lanes</option>{options.lanes.map((value) => <option key={value} value={value}>{value}</option>)}</select></label>
          <label className="field-label"><span className="sr-only">Filter by carrier</span><select className="field-input" value={filters.carrier} onChange={(event) => updateFilter('carrier', event.target.value)}><option value="">All carriers</option>{options.carriers.map((value) => <option key={value} value={value}>{value}</option>)}</select></label>
          <label className="field-label"><span className="sr-only">Filter by excursion presence</span><select className="field-input" value={filters.has_excursions} onChange={(event) => updateFilter('has_excursions', event.target.value)}><option value="">Any excursion state</option><option value="true">Has excursions</option><option value="false">No excursions</option></select></label>
          <label className="field-label"><span className="sr-only">Filter by episode status</span><select className="field-input" value={filters.excursion_status} onChange={(event) => updateFilter('excursion_status', event.target.value)}><option value="">Any episode status</option><option value="COMPLETE">COMPLETE</option><option value="GAP_AFFECTED">GAP AFFECTED</option><option value="INCOMPLETE">INCOMPLETE</option></select></label>
          <button className="button-secondary" onClick={() => { setSkip(0); setFilters(INITIAL_FILTERS) }}><X size={15} /> Clear filters</button>
        </div>
        <div className="mt-5">
          {loading ? <LoadingState label="Loading shipment results" /> : error ? <ErrorState message={error} onRetry={() => load(skip)} /> : page.items.length === 0 ? <EmptyState title="No matching shipments" detail="Try changing or clearing the filters." /> : (
            <div className="table-scroll"><table className="data-table"><thead><tr><th>Shipment / logger</th><th>Product</th><th>Lane</th><th>Carrier</th><th>Origin</th><th>Destination</th><th>Dispatch</th><th>Delivery</th></tr></thead><tbody>{page.items.map((item) => <tr key={item.shipment_id}><td><Link to={`/shipments/${encodeURIComponent(item.shipment_id)}`} className="font-semibold text-navy-900 hover:text-ocean-700">{item.shipment_id}</Link><span className="block text-xs text-slate-400">{item.logger_id}</span></td><td>{item.product_id}</td><td>{item.lane}</td><td>{item.carrier}</td><td>{item.origin}</td><td>{item.destination}</td><td>{new Date(item.dispatch_time).toLocaleString()}</td><td>{item.delivery_time ? new Date(item.delivery_time).toLocaleString() : 'In transit'}</td></tr>)}</tbody></table></div>
          )}
        </div>
        <div className="mt-5 flex items-center justify-between border-t border-slate-100 pt-4"><button className="button-secondary" disabled={skip === 0 || loading} onClick={() => setSkip(Math.max(0, skip - PAGE_SIZE))}>Previous</button><span className="text-xs text-slate-500">Showing {start}–{end} of {page.total}</span><button className="button-secondary" disabled={skip + page.items.length >= page.total || loading} onClick={() => setSkip(skip + PAGE_SIZE)}>Next</button></div>
      </section>
    </>
  )
}
