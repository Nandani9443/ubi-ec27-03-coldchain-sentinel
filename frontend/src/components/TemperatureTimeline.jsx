import { CartesianGrid, Line, LineChart, ReferenceArea, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { EmptyState } from './AsyncState'

export default function TemperatureTimeline({ readings = [], min, max }) {
  const low = Number(min)
  const high = Number(max)
  const hasLimits = Number.isFinite(low) && Number.isFinite(high)
  return (
    <div className="chart-frame">
      <div className="mb-4 flex flex-wrap items-center gap-x-5 gap-y-2 text-xs text-slate-500">
        <span className="flex items-center gap-2"><span className="h-2.5 w-2.5 rounded-sm bg-teal-200" /> Normal storage range</span>
        <span className="flex items-center gap-2"><span className="h-[2px] w-4 bg-ocean-600" /> Product temperature limit</span>
        {readings.length > 0 && <span className="flex items-center gap-2"><span className="h-[2px] w-4 bg-navy-800" /> Logger reading</span>}
      </div>
      {readings.length > 0 ? (
        <div className="h-[280px] w-full" role="img" aria-label="Shipment temperature readings over time with product limits">
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={readings} margin={{ top: 8, right: 12, left: 0, bottom: 4 }}>
              <CartesianGrid stroke="#e8eef3" vertical={false} />
              <XAxis dataKey="time" tick={{ fill: '#64748b', fontSize: 11 }} />
              <YAxis unit="°C" tick={{ fill: '#64748b', fontSize: 11 }} domain={['auto', 'auto']} />
              <Tooltip />
              {hasLimits && <ReferenceArea y1={low} y2={high} fill="#99f6e4" fillOpacity={0.25} />}
              {hasLimits && <><ReferenceLine y={low} stroke="#17839b" strokeDasharray="4 4" /><ReferenceLine y={high} stroke="#17839b" strokeDasharray="4 4" /></>}
              <Line type="monotone" dataKey="temperature_celsius" stroke="#173c57" strokeWidth={2} dot={false} isAnimationActive={false} />
            </LineChart>
          </ResponsiveContainer>
        </div>
      ) : (
        <div className="relative h-[280px] overflow-hidden rounded-xl border border-dashed border-slate-200 bg-slate-50/80">
          {hasLimits && <div className="absolute left-0 right-0 top-[34%] h-[32%] border-y border-teal-300/50 bg-teal-100/50" aria-hidden="true" />}
          {hasLimits && <><div className="absolute left-0 right-0 top-[34%] border-t border-dashed border-ocean-600" /><div className="absolute left-0 right-0 top-[66%] border-t border-dashed border-ocean-600" /></>}
          <div className="relative z-10 flex h-full items-center justify-center p-4"><EmptyState title="Reading history is not available" detail="The current API does not expose timestamped logger readings. No synthetic temperature points are shown. Product-specific normal limits are shown as a reference band." /></div>
        </div>
      )}
      {hasLimits && <p className="mt-3 text-xs text-slate-500">Configured normal range: <strong className="text-slate-700">{min}°C to {max}°C</strong>. Excursion bands are product-specific and are not inferred from this range.</p>}
    </div>
  )
}
