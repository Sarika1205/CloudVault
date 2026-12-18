/** Overview and storage insights. */
import { useQuery } from '@tanstack/react-query'
import { ArrowRight, CloudUpload } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { get, KIND_LABEL, plural, size, type Event, type Insights, type Listing } from '../api'
import { chooseFiles } from '../actions'
import { Bones, Empty, Failed, useMe, useTitle } from '../ui'
import { EventRow } from './activity'
import { FileStrip } from './drive'

const useInsights = () => useQuery({ queryKey: ['insights'], queryFn: () => get<Insights>('/insights') })

// --- overview -------------------------------------------------------------------------------------

export function OverviewPage() {
  useTitle('Overview')
  const me = useMe().data!
  const insights = useInsights()
  const recent = useQuery({ queryKey: ['items', 'overview'], queryFn: () => get<Listing>('/items?view=recent') })
  const activity = useQuery({ queryKey: ['activity', 'overview'], queryFn: () => get<{ events: Event[] }>('/activity') })
  const duplicates = useQuery({ queryKey: ['duplicates'], queryFn: () => get<{ groups: unknown[]; reclaimable: number }>('/duplicates') })
  const hour = new Date().getHours()
  const hello = `${hour < 5 ? 'Good night' : hour < 12 ? 'Good morning' : hour < 18 ? 'Good afternoon' : 'Good evening'}, ${me.name.split(' ')[0]}`
  const d = insights.data
  if (insights.isError) return <Failed error={insights.error} retry={() => insights.refetch()} />
  const groups = duplicates.data?.groups.length ?? 0
  return (
    <>
      <div className="page-head"><h1>{hello}</h1></div>
      {!d ? <Bones n={3} height={90} /> : !d.files ? (
        <Empty title="Put your first files in the vault" actions={<button className="btn primary big" onClick={() => chooseFiles(null)}><CloudUpload size={19} /> Upload files</button>}>
          Try a folder of phone photos. Copies are found while you watch, even the ones a messaging app made smaller.
        </Empty>
      ) : (
        <>
          <div className="hello">
            <div className="storage">
              <div><span className="hero-num num">{size(d.logical)}</span> <span className="muted num">in {plural(d.files, 'file')}</span></div>
              <SpaceBar d={d} />
              <p className="muted num">{d.logical - d.stored > 1024 * 100 ? `Storing it takes ${size(d.stored)}, because shared pieces are kept once.` : `${size(Math.max(0, d.quota - d.logical))} free of ${size(d.quota)}.`}</p>
            </div>
            <div className="callout">
              {groups ? (
                <>
                  <h2>{plural(groups, 'group')} of look-alikes</h2>
                  <p className="muted num">{duplicates.data!.reclaimable ? `Removing the safe copies frees ${size(duplicates.data!.reclaimable)}. You decide on each one.` : 'Compare them side by side and keep the best one.'}</p>
                  <Link className="btn primary" to="/duplicates">Review duplicates <ArrowRight size={16} /></Link>
                </>
              ) : (
                <><h2>No duplicates</h2><p className="muted">New photos and videos are compared with everything you already have as soon as they arrive.</p></>
              )}
            </div>
          </div>
          <section className="section">
            <div className="row between"><h2>Recent files</h2><Link to="/recent" className="small">See all</Link></div>
            {recent.data ? <FileStrip files={recent.data.files.slice(0, 6)} /> : <Bones n={1} height={170} />}
          </section>
          {!!activity.data?.events.length && (
            <section className="section timeline">
              <div className="row between"><h2 style={{ margin: 0 }}>Latest activity</h2><Link to="/activity" className="small">See all</Link></div>
              <ul>{activity.data.events.slice(0, 6).map((e) => <EventRow key={e.id} event={e} />)}</ul>
            </section>
          )}
        </>
      )}
    </>
  )
}
/** One bar for the whole quota: what is stored, what old versions and the trash hold, and what is free. */
function SpaceBar({ d }: { d: Insights }) {
  const total = Math.max(d.quota, d.logical)
  const live = Math.max(0, d.logical - d.trash - d.old_versions)
  const parts = [['Files', live, 'var(--s1)'], ['Older versions', d.old_versions, 'var(--s2)'], ['Trash', d.trash, 'var(--ink-3)']] as const
  return (
    <div className="stack" style={{ gap: 9 }}>
      <div className="spacebar" role="img" aria-label={parts.map(([n, v]) => `${n} ${size(v)}`).join(', ')}>{parts.filter(([, v]) => v > 0).map(([n, v, c]) => <i key={n} title={`${n}: ${size(v)}`} style={{ width: `${(v / total) * 100}%`, background: c }} />)}</div>
      <div className="legend num">{parts.filter(([, v], i) => !i || v > 0).map(([n, v, c]) => <span key={n}><i style={{ background: c }} />{n} {size(v)}</span>)}</div>
    </div>
  )
}

// --- insights -------------------------------------------------------------------------------------

export function InsightsPage() {
  useTitle('Insights')
  const insights = useInsights()
  const d = insights.data
  if (insights.isError) return <Failed error={insights.error} retry={() => insights.refetch()} />
  if (!d) return <><div className="page-head"><h1>Insights</h1></div><Bones n={4} height={110} /></>
  const saved = Math.max(0, d.logical - d.stored)
  return (
    <>
      <div className="page-head"><div><h1>Insights</h1><p>Where your storage goes, measured from the files themselves.</p></div></div>
      <dl className="figs num">
        <div><dt>Your files</dt><dd>{size(d.logical)}<small>of {size(d.quota)}</small></dd></div>
        <div><dt>Actually stored</dt><dd>{size(d.stored)}<small>{plural(d.chunks, 'encrypted chunk')}</small></dd></div>
        <div><dt>Saved by sharing chunks</dt><dd>{size(saved)}<small>{d.logical ? Math.round((saved / d.logical) * 100) : 0}% less</small></dd></div>
        <div><dt>Safe to clean up</dt><dd>{size(d.reclaimable)}<small><Link to="/duplicates">{plural(d.duplicate_files, 'duplicate')}</Link></small></dd></div>
        <div><dt>In trash</dt><dd>{size(d.trash)}<small><Link to="/trash">{plural(d.trash_files, 'file')}</Link></small></dd></div>
      </dl>
      <div className="cols">
        <section><h2 style={{ marginBottom: 14 }}>By type</h2><Bars rows={d.by_kind.filter((k) => k.count).map((k) => ({ name: KIND_LABEL[k.kind], value: k.bytes, note: plural(k.count, 'file') }))} /></section>
        <section><h2 style={{ marginBottom: 14 }}>By folder</h2><Bars rows={d.by_folder.map((f) => ({ name: f.name, value: f.bytes }))} /></section>
        <section>
          <h2>Growth</h2>
          <p className="small muted" style={{ marginBottom: 12 }}>{d.forecast ? `Growing ${size(d.forecast.per_day)} a day over ${d.forecast.based_on_days} days. At that pace there is room for about ${plural(d.forecast.days_left, 'more day').replace('more days', 'more days')}.` : 'A forecast appears after a week of use.'}</p>
          <Lines rows={d.growth.map((g) => ({ day: g.day, a: g.logical, b: g.stored }))} names={['Your files', 'Actually stored']} format={size} />
        </section>
        <section>
          <h2>Transfers</h2>
          <p className="small muted" style={{ marginBottom: 12 }}>Files in and out in the last 30 days.</p>
          <Columns rows={d.traffic} />
        </section>
      </div>
      {!!d.largest.length && <section className="section"><div className="row"><h2>Largest files</h2></div><FileStrip files={d.largest.slice(0, 6)} /></section>}
      {!!d.inactive.length && <section className="section"><div className="row"><h2>Not opened for six months</h2></div><FileStrip files={d.inactive} /></section>}
    </>
  )
}

function Bars({ rows }: { rows: { name: string; value: number; note?: string }[] }) {
  if (!rows.length) return <p className="muted small">Nothing to show yet.</p>
  const max = Math.max(...rows.map((r) => r.value), 1)
  return <ul className="bars">{rows.map((r) => <li key={r.name}><span className="clip" title={r.name}>{r.name}</span><span className="track"><i style={{ width: `${(r.value / max) * 100}%` }} title={`${r.name}: ${size(r.value)}`} /></span><span className="val num">{size(r.value)}{r.note && <span className="faint">, {r.note}</span>}</span></li>)}</ul>
}

function useWidth() {
  const ref = useRef<HTMLDivElement>(null)
  const [w, setW] = useState(480)
  useEffect(() => {
    const o = new ResizeObserver(([e]) => setW(Math.max(240, e.contentRect.width)))
    o.observe(ref.current!)
    return () => o.disconnect()
  }, [])
  return [ref, w] as const
}
const shortDay = (d: string) => new Date(d + 'T12:00').toLocaleDateString(undefined, { day: 'numeric', month: 'short' })
const H = 190
const L = 58

function Lines({ rows, names, format }: { rows: { day: string; a: number; b: number }[]; names: [string, string]; format: (n: number) => string }) {
  const [ref, w] = useWidth()
  const [at, setAt] = useState<number | null>(null)
  const max = Math.max(...rows.map((r) => Math.max(r.a, r.b)), 1) * 1.08
  const x = (i: number) => L + (rows.length > 1 ? (i / (rows.length - 1)) * (w - L - 12) : (w - L) / 2)
  const y = (v: number) => 8 + (1 - v / max) * (H - 34)
  const path = (k: 'a' | 'b') => rows.map((r, i) => `${i ? 'L' : 'M'}${x(i)} ${y(r[k])}`).join('')
  const series = [['a', 'var(--s1)'], ['b', 'var(--s2)']] as const
  const row = at === null ? null : rows[at]
  return (
    <div ref={ref}>
      {rows.length < 2 ? <p className="muted small">The chart starts tomorrow: one point is measured each day.</p> : (
        <>
          <div className="legend" style={{ marginBottom: 8 }}><span><i />{names[0]}</span><span className="two"><i />{names[1]}</span></div>
          <div className="chart" onPointerLeave={() => setAt(null)} onPointerMove={(e) => { const b = e.currentTarget.getBoundingClientRect(); setAt(Math.max(0, Math.min(rows.length - 1, Math.round(((e.clientX - b.left - L) / (w - L - 12)) * (rows.length - 1))))) }}>
            <svg width={w} height={H} role="img" aria-label={`${names.join(' and ')} per day`}>
              {[0, 0.5, 1].map((t) => <g key={t}><line className="grid" x1={L} x2={w} y1={y((max / 1.08) * t)} y2={y((max / 1.08) * t)} /><text className="axis" x={L - 8} y={y((max / 1.08) * t) + 4} textAnchor="end">{format((max / 1.08) * t)}</text></g>)}
              {[0, rows.length - 1].map((i) => <text key={i} className="axis" x={x(i)} y={H - 4} textAnchor={i ? 'end' : 'start'}>{shortDay(rows[i].day)}</text>)}
              {series.map(([k, c]) => <path key={k} d={path(k)} fill="none" stroke={c} strokeWidth={2} strokeLinejoin="round" />)}
              {row && <><line className="grid" x1={x(at!)} x2={x(at!)} y1={4} y2={H - 26} style={{ stroke: 'var(--line-2)' }} />{series.map(([k, c]) => <circle key={k} cx={x(at!)} cy={y(row[k])} r={4.5} fill={c} stroke="var(--surface)" strokeWidth={2} />)}</>}
            </svg>
            {row && <div className="tip num" style={{ left: Math.min(x(at!) + 12, w - 190), top: 6 }}>{shortDay(row.day)}<div className="legend"><span><i />{names[0]} {format(row.a)}</span><span className="two"><i />{names[1]} {format(row.b)}</span></div></div>}
          </div>
          <details className="data"><summary>Show as table</summary><div className="scroll"><table className="table num"><thead><tr><th>Day</th><th>{names[0]}</th><th>{names[1]}</th></tr></thead><tbody>{rows.map((r) => <tr key={r.day}><td>{shortDay(r.day)}</td><td>{format(r.a)}</td><td>{format(r.b)}</td></tr>)}</tbody></table></div></details>
        </>
      )}
    </div>
  )
}

function Columns({ rows }: { rows: { day: string; up: number; down: number }[] }) {
  const [ref, w] = useWidth()
  const [at, setAt] = useState<number | null>(null)
  const byDay = new Map(rows.map((r) => [r.day, r]))
  const days = Array.from({ length: 30 }, (_, i) => {
    const d = new Date(Date.now() - (29 - i) * 864e5).toISOString().slice(0, 10)
    return byDay.get(d) ?? { day: d, up: 0, down: 0 }
  })
  const max = Math.max(...days.map((r) => Math.max(r.up, r.down)), 1)
  const slot = (w - 34) / 30
  const bar = Math.max(2, Math.min(9, (slot - 4) / 2))
  const h = (v: number) => (v / max) * (H - 40)
  const shape = (x: number, v: number) => { const t = H - 26 - h(v); const r = Math.min(3, bar / 2, h(v)); return `M${x} ${H - 26}V${t + r}Q${x} ${t} ${x + r} ${t}H${x + bar - r}Q${x + bar} ${t} ${x + bar} ${t + r}V${H - 26}Z` }
  const row = at === null ? null : days[at]
  return (
    <div ref={ref}>
      {!rows.length ? <p className="muted small">No uploads or downloads in this period.</p> : (
        <>
          <div className="legend" style={{ marginBottom: 8 }}><span><i />Uploads</span><span className="two"><i />Downloads</span></div>
          <div className="chart" onPointerLeave={() => setAt(null)} onPointerMove={(e) => { const b = e.currentTarget.getBoundingClientRect(); setAt(Math.max(0, Math.min(29, Math.floor((e.clientX - b.left - 34) / slot)))) }}>
            <svg width={w} height={H} role="img" aria-label="Uploads and downloads per day">
              {[0, max].map((v) => <g key={v}><line className="grid" x1={34} x2={w} y1={H - 26 - h(v)} y2={H - 26 - h(v)} /><text className="axis" x={26} y={H - 22 - h(v)} textAnchor="end">{v}</text></g>)}
              {row && <rect x={34 + at! * slot} y={6} width={slot} height={H - 32} fill="var(--hover)" />}
              {days.map((r, i) => { const x = 34 + i * slot + (slot - bar * 2 - 2) / 2; return <g key={r.day}>{r.up > 0 && <path d={shape(x, r.up)} fill="var(--s1)" />}{r.down > 0 && <path d={shape(x + bar + 2, r.down)} fill="var(--s2)" />}</g> })}
              <text className="axis" x={34} y={H - 4}>{shortDay(days[0].day)}</text><text className="axis" x={w} y={H - 4} textAnchor="end">Today</text>
            </svg>
            {row && <div className="tip num" style={{ left: Math.max(0, Math.min(34 + at! * slot - 50, w - 140)), top: -8 }}>{shortDay(row.day)}<div className="legend"><span><i />{plural(row.up, 'upload')}</span><span className="two"><i />{plural(row.down, 'download')}</span></div></div>}
          </div>
          <details className="data"><summary>Show as table</summary><div className="scroll"><table className="table num"><thead><tr><th>Day</th><th>Uploads</th><th>Downloads</th></tr></thead><tbody>{rows.map((r) => <tr key={r.day}><td>{shortDay(r.day)}</td><td>{r.up}</td><td>{r.down}</td></tr>)}</tbody></table></div></details>
        </>
      )}
    </div>
  )
}
