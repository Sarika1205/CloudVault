/** Review copies side by side and decide what stays. Nothing is removed without a choice made here. */
import { useQuery } from '@tanstack/react-query'
import { Blend, Columns2, Minus, Pause, Play, Plus, RefreshCw, SquareSplitHorizontal, Trash2 } from 'lucide-react'
import { useEffect, useRef, useState, type PointerEvent as P } from 'react'
import { ago, clock, get, plural, post, refresh, refreshDrive, size, time, type Category, type DupGroup, type DupMember } from '../api'
import { useActions } from '../actions'
import { fail, toast } from '../stores'
import { Bones, Empty, Failed, Mark, Spinner, Thumb, useAsk, useTitle } from '../ui'
import { SHOWS, useZoom } from './viewer'

export const CATEGORY: Record<Category, { label: string; tone: string; text: string }> = {
  exact: { label: 'Exact copy', tone: 'good', text: 'Every byte is the same. The vault already stores the data once, so removing copies tidies your folders.' },
  identical: { label: 'Same picture', tone: 'accent', text: 'The same shot saved again: resized, recompressed or converted. Keeping the best one loses nothing.' },
  near: { label: 'Edited version', tone: 'warn', text: 'The same shot with changes such as a crop, a filter or a trim. Look before you remove one.' },
  similar: { label: 'Similar shots', tone: '', text: 'Different photos of the same moment. Nothing is selected for removal; pick a favourite if you like.' },
}
const word = (g: DupGroup) => (g.media === 'video' && g.category === 'identical' ? 'Same video' : CATEGORY[g.category].label)

export function DuplicatesPage() {
  useTitle('Duplicates')
  const ask = useAsk()
  const data = useQuery({
    queryKey: ['duplicates'],
    queryFn: () => get<{ groups: DupGroup[]; reclaimable: number; pending: number; last_scan: string | null; failed: number }>('/duplicates'),
    refetchInterval: (q) => (q.state.data?.pending ? 4000 : false),
  })
  const [only, setOnly] = useState<Category | ''>('')
  const [id, setId] = useState<number | null>(null)
  const [scanning, setScanning] = useState(false)
  const all = data.data?.groups ?? []
  const groups = all.filter((g) => !only || g.category === only)
  const at = Math.max(0, groups.findIndex((g) => g.id === id))
  const group = groups[at]
  const scan = () => {
    setScanning(true)
    post('/duplicates/scan').catch(fail)
    setTimeout(() => { setScanning(false); refresh('duplicates') }, 2500)
  }
  const go = (by: number) => {
    const next = groups[(at + by + groups.length) % groups.length]
    if (!next) return
    setId(next.id)
    document.getElementById(`g${next.id}`)?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }
  const exact = all.filter((g) => g.category === 'exact')
  const cleanExact = () =>
    ask({
      title: `Tidy up ${plural(exact.length, 'group')} of exact copies?`, confirm: 'Keep one of each',
      text: `In each group the suggested file stays and ${plural(exact.reduce((n, g) => n + g.members.length - 1, 0), 'copy').replace('copys', 'copies')} with the same bytes move to the trash. Copies you have shared stop being available to others.`,
      run: async () => {
        for (const g of exact) {
          const keep = (g.members.find((m) => m.suggested) ?? g.members[0]).id
          await post(`/duplicates/${g.id}/resolve`, { keep: [keep], remove: g.members.filter((m) => m.id !== keep).map((m) => m.id) })
        }
        refreshDrive()
        toast('Exact copies moved to the trash', 'good')
      },
    })

  if (data.isPending) return <><div className="page-head"><h1>Duplicates</h1></div><Bones n={5} height={80} /></>
  if (data.isError) return <Failed error={data.error} retry={() => data.refetch()} />
  const { pending, last_scan, failed, reclaimable } = data.data
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Duplicates</h1>
          <p className="num">
            {all.length ? <>{plural(all.length, 'group')} to look at. {reclaimable ? <>Removing the safe copies frees <b>{size(reclaimable)}</b>.</> : 'The safe copies already share their storage.'}</> : 'Photos and videos are compared by what they show, not by name.'}
            {pending > 0 ? <> Analysing {plural(pending, 'new file')}.</> : last_scan && <span className="faint"> Checked {ago(last_scan)}.</span>}
            {failed > 0 && <span className="faint"> {plural(failed, 'file')} could not be analysed.</span>}
          </p>
        </div>
        <div className="row">
          {exact.length > 1 && <button className="btn" onClick={cleanExact}>Tidy exact copies</button>}
          <button className="btn" disabled={scanning} onClick={scan}>{scanning || pending ? <Spinner size={16} /> : <RefreshCw size={16} />} Scan again</button>
        </div>
      </div>
      {!all.length ? (
        <Empty title={pending ? 'Looking at your files' : 'No duplicates'} seed="ff00c3a5f00f5ac3">
          {pending ? 'Results appear here as each photo and video is analysed.' : 'Upload some photos or videos. Copies are found even after resizing, recompressing, converting or cropping.'}
        </Empty>
      ) : (
        <>
          <div className="tools"><div className="chips" role="group" aria-label="Filter by kind of match">
            {(['', 'exact', 'identical', 'near', 'similar'] as const).map((c) => {
              const n = c ? all.filter((g) => g.category === c).length : all.length
              return (!c || n > 0) && <button key={c} className="chip num" aria-pressed={only === c} onClick={() => setOnly(c)}>{c ? CATEGORY[c].label : 'All'} {n}</button>
            })}
          </div></div>
          <div className="dup">
            <div className="dup-list" aria-label="Groups">
              {groups.map((g) => (
                <button key={g.id} id={`g${g.id}`} className="dup-item" aria-current={g === group} onClick={() => setId(g.id)}>
                  <span className="fan">{g.members.slice(0, 2).map((m) => <Thumb key={m.id} file={m} />)}</span>
                  <span className="grow"><span className="clip" style={{ display: 'block', fontWeight: 550 }}>{g.members[0].name}</span><span className="small faint num">{word(g)}, {g.members.length} files</span></span>
                </button>
              ))}
            </div>
            {group && <Review key={`${group.id}:${group.members.map((m) => m.id)}`} group={group} go={go} />}
          </div>
        </>
      )}
    </>
  )
}

function Review({ group, go }: { group: DupGroup; go: (by: number) => void }) {
  const { members, category } = group
  const actions = useActions()
  // Similar shots start with everything kept: choosing a favourite is a human decision.
  const [drop, setDrop] = useState(() => new Set(category === 'similar' ? [] : members.filter((m) => !m.suggested).map((m) => m.id)))
  const [pair, setPair] = useState<[number, number]>([0, 1])
  const [busy, setBusy] = useState(false)
  const remove = members.filter((m) => drop.has(m.id))
  const keep = members.filter((m) => !drop.has(m.id))
  const effect = useQuery({ queryKey: ['duplicates', 'effect', group.id, [...drop].join()], queryFn: () => post<{ reclaimable: number; shared: string[] }>(`/duplicates/${group.id}/preview`, { remove: [...drop] }), enabled: drop.size > 0, placeholderData: (old) => old })
  const set = (id: number, gone: boolean) => {
    const next = new Set(drop)
    gone ? next.add(id) : next.delete(id)
    if (next.size === members.length) return toast('Keep at least one copy.')
    setDrop(next)
  }
  const resolve = async () => {
    if (!remove.length || busy) return
    setBusy(true)
    try {
      const r = await post<{ trashed: number[]; days: number }>(`/duplicates/${group.id}/resolve`, { keep: keep.map((m) => m.id), remove: remove.map((m) => m.id) })
      refreshDrive()
      toast(`Moved ${plural(r.trashed.length, 'file')} to trash for ${r.days} days`, 'good', { label: 'Undo', run: () => void post('/items/restore', { files: r.trashed, folders: [] }).then(refreshDrive, fail) })
      go(1)
    } catch (e) {
      fail(e)
    }
    setBusy(false)
  }
  const dismiss = () => post(`/duplicates/${group.id}/dismiss`).then(() => { refresh('duplicates'); toast('These won’t be suggested again'); go(1) }, fail)

  const act = useRef<(e: KeyboardEvent) => void>(() => {})
  act.current = (e) => {
    if (document.querySelector('dialog[open]') || (e.target as HTMLElement).closest('input, textarea, select') || e.ctrlKey || e.metaKey || e.altKey) return
    const n = Number(e.key)
    if (n >= 1 && n <= members.length) set(members[n - 1].id, !drop.has(members[n - 1].id))
    else if (e.key === 'j') go(1)
    else if (e.key === 'k') go(-1)
    else if (e.key === 'x') resolve()
    else if (e.key === 'n') dismiss()
  }
  useEffect(() => {
    const key = (e: KeyboardEvent) => act.current(e)
    addEventListener('keydown', key)
    return () => removeEventListener('keydown', key)
  }, [])
  const best = {
    size: Math.max(...members.map((m) => m.size)), pixels: Math.max(...members.map((m) => (m.width ?? 0) * (m.height ?? 0))),
  }
  const varies = (f: (m: DupMember) => unknown) => new Set(members.map(f)).size > 1
  return (
    <section aria-label={`${word(group)}: ${members[0].name}`}>
      <div className="light">
        <div className="row between wrap" style={{ marginBottom: 12 }}>
          <div className="row"><span className={`tag ${CATEGORY[category].tone}`}>{word(group)}</span>{category !== 'exact' && <span className="small muted num">{Math.round(group.score * (group.score <= 1 ? 100 : 1))}% alike</span>}</div>
        </div>
        {group.media === 'file' ? (
          <div className="row" style={{ justifyContent: 'center', gap: 34, padding: '26px 0' }}>{members.slice(0, 3).map((m) => <Mark key={m.id} value={m.mark} size={112} label={`Content mark of ${m.name}`} />)}</div>
        ) : group.media === 'video' ? <Videos a={members[pair[0]]} b={members[pair[1]]} /> : <Compare a={members[pair[0]]} b={members[pair[1]]} />}
        <p className="small muted" style={{ marginTop: 12, maxWidth: '70ch' }}>{CATEGORY[category].text}</p>
      </div>
      <div className="copies">
        {members.map((m, i) => {
          const gone = drop.has(m.id)
          const pixels = (m.width ?? 0) * (m.height ?? 0)
          return (
            <article key={m.id} className={`copy ${gone ? 'drop-it' : 'keep'}`}>
              <button className="shot" aria-label={members.length > 2 && i ? `Compare ${m.name}` : `Open ${m.name}`} onClick={() => (members.length > 2 && i && !pair.includes(i) ? setPair([0, i]) : actions.open(m, members))}><Thumb file={m} size={30} /></button>
              <div>
                <div className="clip" style={{ fontWeight: 550 }} title={m.name}>{m.name}</div>
                <div className="small faint clip" title={m.location}>{m.location}</div>
              </div>
              <div className="small muted num">
                <span className={varies((x) => x.size) && m.size === best.size ? 'better' : ''}>{size(m.size)}</span>
                {pixels > 0 && <>, <span className={varies((x) => (x.width ?? 0) * (x.height ?? 0)) && pixels === best.pixels ? 'better' : ''}>{m.width} × {m.height}</span></>}
                {m.duration ? `, ${clock(m.duration)}` : ''}
                <div className="faint">{m.taken_at ? `Taken ${time(m.taken_at)}` : `Added ${ago(m.created_at)}`}</div>
                {m.suggested ? <span className="good">Best copy</span> : m.method && <span className="faint">{m.method}</span>}
              </div>
              <div className="seg" role="group" aria-label={`Decision for ${m.name}`}>
                <button aria-pressed={!gone} onClick={() => set(m.id, false)}>Keep</button>
                <button aria-pressed={gone} onClick={() => set(m.id, true)}>Remove</button>
              </div>
            </article>
          )
        })}
      </div>
      <div className="decide">
        <div className="grow" style={{ minWidth: 200 }}>
          <div className="num">{remove.length ? <>{plural(remove.length, 'file')} to trash{effect.data ? effect.data.reclaimable ? <>, <b>{size(effect.data.reclaimable)}</b> freed when it empties</> : ', no extra space used by them' : ''}</> : 'Everything stays'}</div>
          {!!effect.data?.shared.length && drop.size > 0 && <div className="small bad">Shared with others: {effect.data.shared.join(', ')}</div>}
          <div className="small faint hide-s">Keys: <span className="kbd">1</span>–<span className="kbd">{Math.min(9, members.length)}</span> keep or remove, <span className="kbd">x</span> confirm, <span className="kbd">n</span> not duplicates, <span className="kbd">j</span> <span className="kbd">k</span> next and previous</div>
        </div>
        <button className="btn quiet" onClick={dismiss}>Not duplicates</button>
        <button className="btn primary" disabled={!remove.length || busy} onClick={resolve}><Trash2 size={16} /> Move to trash</button>
      </div>
    </section>
  )
}

// --- comparing ------------------------------------------------------------------------------------

type Mode = 'slide' | 'pair' | 'diff'
const picture = (m: DupMember) => (SHOWS.test(m.mime) ? `/api/files/${m.id}/content?inline=1&version=${m.version_id}` : `/api/files/${m.id}/thumb?v=${m.version_id}`)
function Picture({ m, style }: { m: DupMember; style?: React.CSSProperties }) {
  return (
    <>
      <img className="side-img" src={`/api/files/${m.id}/thumb?v=${m.version_id}`} alt="" style={style} />
      <img className="side-img" src={picture(m)} alt={m.name} style={style} draggable={false} />
    </>
  )
}
function Compare({ a, b }: { a: DupMember; b: DupMember }) {
  const [mode, setMode] = useState<Mode>('slide')
  const [cut, setCut] = useState(50)
  const zoom = useZoom()
  const slide = (e: P) => {
    if (e.type === 'pointerdown') e.currentTarget.setPointerCapture(e.pointerId)
    else if (!e.currentTarget.hasPointerCapture(e.pointerId)) return
    const box = e.currentTarget.getBoundingClientRect()
    setCut(Math.max(0, Math.min(100, ((e.clientX - box.left) / box.width) * 100)))
  }
  const labels = <><span className="label a clip">{a.name}</span><span className="label b clip">{b.name}</span></>
  return (
    <div ref={zoom.ref}>
      {mode === 'slide' ? (
        <div className="compare" data-zoom onPointerDown={slide} onPointerMove={slide}>
          <Picture m={b} style={zoom.style} />
          <div className="cut" style={{ clipPath: `inset(0 ${100 - cut}% 0 0)`, background: '#0b0d1f' }}><Picture m={a} style={zoom.style} /></div>
          <div className="rule" style={{ left: `${cut}%` }} />{labels}
          <input className="sr" type="range" min={0} max={100} value={cut} aria-label={`Reveal ${a.name} or ${b.name}`} onChange={(e) => setCut(Number(e.target.value))} />
        </div>
      ) : mode === 'diff' ? (
        <div className="compare" data-zoom {...zoom.handlers} style={{ cursor: 'grab' }}>
          <div className="cut" style={{ isolation: 'isolate', filter: 'brightness(2.5)' }}>
            <img className="side-img" src={picture(a)} alt="" style={zoom.style} /><img className="side-img" src={picture(b)} alt="" style={{ ...zoom.style, mixBlendMode: 'difference' }} />
          </div>
          <span className="label a">Black means equal</span>
        </div>
      ) : (
        <div className="pair">
          <div className="compare" data-zoom {...zoom.handlers}><Picture m={a} style={zoom.style} /><span className="label a clip">{a.name}</span></div>
          <div className="compare" data-zoom {...zoom.handlers}><Picture m={b} style={zoom.style} /><span className="label a clip">{b.name}</span></div>
        </div>
      )}
      <div className="row between wrap" style={{ marginTop: 12 }}>
        <div className="seg" role="group" aria-label="Compare mode">
          {([['slide', SquareSplitHorizontal, 'Slider'], ['pair', Columns2, 'Side by side'], ['diff', Blend, 'Differences']] as const).map(([m, Icon, label]) => <button key={m} aria-pressed={mode === m} onClick={() => setMode(m)}><Icon size={15} /> {label}</button>)}
        </div>
        <div className="row" style={{ gap: 2 }}>
          <button className="icon-btn" aria-label="Zoom out" disabled={zoom.view.s <= 1} onClick={() => zoom.zoom(1 / 1.6, 240, 200)}><Minus size={16} /></button>
          <button className="btn quiet tiny num" onClick={zoom.reset} aria-label="Reset zoom">{Math.round(zoom.view.s * 100)}%</button>
          <button className="icon-btn" aria-label="Zoom in" onClick={() => zoom.zoom(1.6, 240, 200)}><Plus size={16} /></button>
        </div>
      </div>
    </div>
  )
}

/** Two videos on one clock, muted, so a trim or a lower quality is easy to see. */
function Videos({ a, b }: { a: DupMember; b: DupMember }) {
  const refs = [useRef<HTMLVideoElement>(null), useRef<HTMLVideoElement>(null)]
  const [playing, setPlaying] = useState(false)
  const [at, setAt] = useState(0)
  const length = Math.max(a.duration ?? 0, b.duration ?? 0) || 1
  const each = (f: (v: HTMLVideoElement) => void) => refs.forEach((r) => r.current && f(r.current))
  const toggle = () => {
    each((v) => (playing ? v.pause() : void v.play().catch(() => {})))
    setPlaying(!playing)
  }
  return (
    <>
      <div className="pair">
        {[a, b].map((m, i) => (
          <div key={m.id} className="compare" style={{ cursor: 'default' }}>
            <video ref={refs[i]} className="side-img" src={`/api/files/${m.id}/content?inline=1&version=${m.version_id}`} poster={`/api/files/${m.id}/thumb?v=${m.version_id}`} muted playsInline preload="metadata" onTimeUpdate={(e) => !i && setAt(e.currentTarget.currentTime)} onEnded={() => setPlaying(false)} />
            <span className="label a clip">{m.name}</span>
          </div>
        ))}
      </div>
      <div className="row" style={{ marginTop: 12 }}>
        <button className="btn tiny" onClick={toggle}>{playing ? <Pause size={15} /> : <Play size={15} />} {playing ? 'Pause both' : 'Play both'}</button>
        <input className="grow" type="range" min={0} max={length} step={0.1} value={at} aria-label="Position in both videos" onChange={(e) => { const t = Number(e.target.value); setAt(t); each((v) => (v.currentTime = t)) }} />
        <span className="small muted num">{clock(at)} / {clock(length)}</span>
      </div>
    </>
  )
}
