/** Full-screen preview with details, comments and version history. Opened with ?file=<id>. */
import { useQuery } from '@tanstack/react-query'
import { ChevronLeft, ChevronRight, Download, EllipsisVertical, FileQuestion, PanelRight, RotateCcw, Share2, ShieldCheck, Sparkles, Star, Trash2, X } from 'lucide-react'
import { useEffect, useRef, useState, type FormEvent, type PointerEvent as P, type ReactNode } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { ago, ApiError, clock, del, get, KIND_LABEL, post, refresh, refreshDrive, size, time, type Details, type Event, type FileItem } from '../api'
import { around, can, overlay, useActions } from '../actions'
import { fail, toast, useStore } from '../stores'
import { Avatar, Bones, Mark, MenuButton, Spinner, useAction } from '../ui'
import { sentence } from './activity'

export const SHOWS = /^image\/(jpeg|png|gif|webp|avif|bmp)$/
const PLAYS = /^(video\/(mp4|webm|ogg)|audio\/)/
export const textual = (mime: string) => mime.startsWith('text/') || mime === 'application/json' || mime === 'image/svg+xml'

/** Wheel, pinch and drag zoom. The same view can drive several pictures, which keeps them in step. */
export function useZoom() {
  const [view, setView] = useState({ s: 1, x: 0, y: 0 })
  const ref = useRef<HTMLDivElement>(null)
  const points = useRef(new Map<number, { x: number; y: number }>())
  const zoom = (factor: number, px: number, py: number) =>
    setView((v) => {
      const s = Math.max(1, Math.min(10, v.s * factor))
      const k = s / v.s
      return s === 1 ? { s: 1, x: 0, y: 0 } : { s, x: px - (px - v.x) * k, y: py - (py - v.y) * k }
    })
  useEffect(() => {
    const el = ref.current
    if (!el) return
    const wheel = (e: WheelEvent) => {
      e.preventDefault()
      const b = (e.target as HTMLElement).closest('[data-zoom]')?.getBoundingClientRect() ?? el.getBoundingClientRect()
      zoom(Math.exp(-e.deltaY * 0.0016), e.clientX - b.left, e.clientY - b.top)
    }
    el.addEventListener('wheel', wheel, { passive: false })
    return () => el.removeEventListener('wheel', wheel)
  })
  const down = (e: P) => {
    if ((e.target as HTMLElement).closest('button')) return
    points.current.set(e.pointerId, { x: e.clientX, y: e.clientY })
    e.currentTarget.setPointerCapture(e.pointerId)
  }
  const move = (e: P) => {
    const before = points.current.get(e.pointerId)
    if (!before) return
    const others = [...points.current].filter(([id]) => id !== e.pointerId)
    points.current.set(e.pointerId, { x: e.clientX, y: e.clientY })
    if (others.length) {
      const o = others[0][1]
      const b = e.currentTarget.getBoundingClientRect()
      zoom(Math.hypot(e.clientX - o.x, e.clientY - o.y) / (Math.hypot(before.x - o.x, before.y - o.y) || 1), (e.clientX + o.x) / 2 - b.left, (e.clientY + o.y) / 2 - b.top)
    } else setView((v) => (v.s === 1 ? v : { ...v, x: v.x + e.clientX - before.x, y: v.y + e.clientY - before.y }))
  }
  const up = (e: P) => void points.current.delete(e.pointerId)
  return {
    ref, view, reset: () => setView({ s: 1, x: 0, y: 0 }), zoom,
    style: { transform: `translate(${view.x}px, ${view.y}px) scale(${view.s})`, transformOrigin: '0 0' },
    handlers: { onPointerDown: down, onPointerMove: move, onPointerUp: up, onPointerCancel: up },
  }
}

export function Viewer() {
  const { search } = useLocation()
  const id = Number(new URLSearchParams(search).get('file')) || null
  return id ? <Open id={id} /> : null
}
function Open({ id }: { id: number }) {
  const navigate = useNavigate()
  const ref = useRef<HTMLDialogElement>(null)
  const file = useQuery({ queryKey: ['file', id], queryFn: () => get<Details>(`/files/${id}`) })
  const list = useStore(around)
  const [panel, setPanel] = useState(innerWidth > 1000)
  const actions = useActions()
  useEffect(() => {
    ref.current!.showModal()
  }, [])
  const show = (next: number | null) => {
    const here = new URLSearchParams(location.search)
    next ? here.set('file', String(next)) : here.delete('file')
    navigate({ search: here.toString() }, { replace: true })
  }
  const at = list.indexOf(id)
  const step = (by: number) => at >= 0 && list[at + by] && show(list[at + by])
  const f = file.data
  const key = (e: React.KeyboardEvent) => {
    if ((e.target as HTMLElement).closest('input, textarea, video, audio')) return
    if (e.key === 'ArrowRight') step(1)
    if (e.key === 'ArrowLeft') step(-1)
    if (e.key === 'i') setPanel((v) => !v)
  }
  return (
    <dialog ref={ref} className="viewer" aria-label={f?.name ?? 'File preview'} onCancel={(e) => { e.preventDefault(); show(null) }} onKeyDown={key}>
      <div className="frame">
        <div className="bar">
          <button className="icon-btn" aria-label="Close preview" onClick={() => show(null)}><X size={20} /></button>
          <b className="clip grow" style={{ fontWeight: 560 }}>{f?.name}</b>
          {f && (
            <>
              <button className={`icon-btn ${f.starred ? 'on' : ''}`} aria-label={f.starred ? 'Remove star' : 'Add star'} aria-pressed={f.starred} onClick={() => actions.star([f])}><Star size={18} fill={f.starred ? 'currentColor' : 'none'} /></button>
              {can(f.role, 'owner') && <button className="icon-btn" aria-label="Share" onClick={() => overlay.set({ kind: 'share', item: f })}><Share2 size={18} /></button>}
              {can(f.role, 'downloader') && <button className="icon-btn" aria-label="Download" onClick={() => actions.download([f])}><Download size={18} /></button>}
              <button className="icon-btn" aria-label="Details" aria-pressed={panel} onClick={() => setPanel(!panel)}><PanelRight size={18} /></button>
              <MenuButton label="More actions" entries={() => actions.menu([f]).filter((e) => e === 'line' || (!!e && !['Open', 'Download'].includes(e.label))).map((e) => (e && e !== 'line' && e.label === 'Move to trash' ? { ...e, run: () => { show(null); actions.trash([f]) } } : e))}><EllipsisVertical size={18} /></MenuButton>
            </>
          )}
        </div>
        <div className="stage">
          {file.isPending ? <Spinner size={30} /> : file.isError ? (
            <div className="empty"><FileQuestion size={40} /><h2>{file.error instanceof ApiError && file.error.status === 404 ? 'This file is gone' : 'This file didn’t load'}</h2><p>{file.error instanceof ApiError && file.error.status === 404 ? 'It was deleted, or you no longer have access.' : file.error.message}</p></div>
          ) : <Preview key={f!.version_id} file={f!} base={`/api/files/${f!.id}`} download={can(f!.role, 'downloader') ? () => actions.download([f!]) : undefined} />}
          {at > 0 && <button className="icon-btn step prev" aria-label="Previous file" onClick={() => step(-1)}><ChevronLeft size={22} /></button>}
          {at >= 0 && at < list.length - 1 && <button className="icon-btn step next" aria-label="Next file" onClick={() => step(1)}><ChevronRight size={22} /></button>}
        </div>
        {f && panel && <Inspect key={f.id} file={f} leave={() => show(null)} />}
      </div>
    </dialog>
  )
}

export function Preview({ file, base, download }: { file: FileItem; base: string; download?: () => void }) {
  const zoom = useZoom()
  const [broken, setBroken] = useState(false)
  const src = `${base}/content?inline=1`
  const text = useQuery({ queryKey: ['text', file.version_id], queryFn: () => get<{ text: string; truncated: boolean }>(`/files/${file.id}/text`), enabled: textual(file.mime) && !base.includes('/s/') })
  if (!broken) {
    if (SHOWS.test(file.mime)) return (
      <div ref={zoom.ref} data-zoom {...zoom.handlers} onDoubleClick={(e) => { const b = e.currentTarget.getBoundingClientRect(); zoom.view.s > 1 ? zoom.reset() : zoom.zoom(2.5, e.clientX - b.left, e.clientY - b.top) }} style={{ width: '100%', height: '100%', display: 'grid', placeItems: 'center', overflow: 'hidden', minHeight: 0, cursor: zoom.view.s > 1 ? 'grab' : 'zoom-in' }}>
        <div style={{ width: '100%', height: '100%', minHeight: 0, display: 'grid', placeItems: 'center', ...zoom.style }}>
          <img src={src} alt={file.name} draggable={false} onError={() => setBroken(true)} style={{ width: '100%', height: '100%', minHeight: 0 }} />
        </div>
      </div>
    )
    if (PLAYS.test(file.mime) && file.kind === 'video') return <video src={src} controls autoPlay playsInline poster={file.thumb ? `${base}/thumb` : undefined} onError={() => setBroken(true)} />
    if (file.kind === 'audio') return <div className="stack" style={{ justifyItems: 'center' }}><Mark value={file.mark} size={150} /><audio src={src} controls autoPlay onError={() => setBroken(true)} /></div>
    if (file.mime === 'application/pdf') return <iframe src={src} title={file.name} />
    if (text.data) return <pre tabIndex={0}>{text.data.text}{text.data.truncated && '\n\nOnly the first 256 KB are shown. Download the file to see the rest.'}</pre>
    if (text.isLoading) return <Spinner size={30} />
  }
  return (
    <div className="empty">
      {file.thumb ? <img src={`${base}/thumb`} alt={file.name} style={{ maxHeight: '50vh' }} /> : <Mark value={file.mark} size={130} />}
      <h2>No preview for this format</h2>
      <p style={{ color: '#b0b5d6' }}>{download ? 'Download it to open it on your device.' : 'The owner allows viewing only, and browsers can’t show this format.'}</p>
      {download && <button className="btn primary" onClick={download}><Download size={17} /> Download</button>}
    </div>
  )
}

// --- side panel -----------------------------------------------------------------------------------

type Tab = 'Details' | 'Comments' | 'History'
function Inspect({ file, leave }: { file: Details; leave: () => void }) {
  const [tab, setTab] = useState<Tab>('Details')
  return (
    <aside className="inspect" aria-label="File information">
      <div className="seg" role="tablist">{(['Details', 'Comments', 'History'] as Tab[]).map((t) => <button key={t} role="tab" aria-selected={tab === t} onClick={() => setTab(t)} style={{ flex: 1, justifyContent: 'center' }}>{t}</button>)}</div>
      {tab === 'Details' ? <About file={file} leave={leave} /> : tab === 'Comments' ? <Comments file={file} /> : <History file={file} />}
    </aside>
  )
}
const Fact = ({ name, children }: { name: string; children: ReactNode }) => <><dt>{name}</dt><dd>{children}</dd></>

function About({ file, leave }: { file: Details; leave: () => void }) {
  const check = useAction()
  const [proof, setProof] = useState<{ ok: boolean; reason: string | null } | null>(null)
  const shared = file.chunks?.filter((c) => c.refs > 1).reduce((s, c) => s + c.size, 0) ?? 0
  return (
    <>
      <div className="row" style={{ gap: 14 }}>
        <Mark value={file.mark} size={66} label="Content mark" />
        <p className="small muted">This mark is drawn from the file’s contents. Files with identical bytes always have the same one.</p>
      </div>
      <dl className="facts">
        <Fact name="Type">{KIND_LABEL[file.kind]}{file.category ? `, ${file.category.toLowerCase()}` : ''}</Fact>
        <Fact name="Size"><span className="num">{size(file.size)}</span></Fact>
        {file.width && <Fact name="Dimensions"><span className="num">{file.width} × {file.height}</span></Fact>}
        {file.duration ? <Fact name="Length"><span className="num">{clock(file.duration)}</span></Fact> : null}
        {file.camera && <Fact name="Camera">{file.camera}</Fact>}
        {file.taken_at && <Fact name="Taken">{time(file.taken_at)}</Fact>}
        <Fact name="Owner">{file.owner.me ? 'You' : file.owner.name}</Fact>
        {file.role === 'owner' && <Fact name="Location"><Link to={file.folder_id ? `/drive/${file.folder_id}` : '/drive'} onClick={leave}>{file.path.length ? file.path.map((p) => p.name).join(' / ') : 'My Drive'}</Link></Fact>}
        <Fact name="Added">{time(file.created_at)}</Fact>
        <Fact name="Changed">{time(file.modified_at)}</Fact>
        {file.analysis === 'failed' && <Fact name="Analysis"><span className="bad">{file.analysis_error ?? 'This file could not be analysed.'}</span></Fact>}
      </dl>
      {!!file.chunks?.length && (
        <section className="stack">
          <h3>How it is stored</h3>
          <div className="strata" role="img" aria-label={`${file.chunks.length} encrypted chunks, ${size(shared)} shared with other files`}>
            {file.chunks.map((c, i) => <i key={i} className={c.refs > 1 ? 'shared' : ''} style={{ flexGrow: c.size }} title={`Chunk ${i + 1}: ${size(c.size)}, ${c.refs > 1 ? `used ${c.refs} times` : 'only here'}`} />)}
          </div>
          <div className="legend num"><span><i />Only here, {size(file.size - shared)}</span><span className="two"><i />Shared, {size(shared)}</span></div>
          <p className="small muted">{file.unique_bytes ? `Deleting this file for good would free ${size(file.unique_bytes)}.` : 'Everything in this file is also used elsewhere, so it takes no extra space.'}</p>
        </section>
      )}
      {['document', 'code'].includes(file.kind) && <Insight file={file} />}
      {can(file.role, 'downloader') && (
        <section className="stack">
          <h3>Integrity</h3>
          <p className="mono faint" style={{ overflowWrap: 'anywhere', fontSize: 11 }}>SHA-256 {file.sha256}</p>
          <button className="btn" disabled={check.busy} onClick={() => check.run(async () => setProof(await post<{ ok: boolean; reason: string | null }>(`/files/${file.id}/verify`)))}>
            {check.busy ? <Spinner size={16} /> : <ShieldCheck size={16} />} {check.busy ? 'Reading every byte' : 'Check this file'}
          </button>
          {proof && <p className={`small ${proof.ok ? 'good' : 'bad'}`} role="status">{proof.ok ? 'Intact. Every byte matches what was uploaded.' : proof.reason ?? 'This file is damaged.'}</p>}
          {check.error && <p className="form-error">{check.error}</p>}
        </section>
      )}
    </>
  )
}

interface Summary { summary: { text: string; locator: string }[]; entities: Record<string, string[]>; category: string | null; suggested_name: string | null; related: FileItem[] }
function Insight({ file }: { file: Details }) {
  const [on, setOn] = useState(false)
  const actions = useActions()
  const data = useQuery({ queryKey: ['insight', file.version_id], queryFn: () => get<Summary>(`/files/${file.id}/insight`), enabled: on, staleTime: Infinity, retry: false })
  if (!on) return <button className="btn" onClick={() => setOn(true)}><Sparkles size={16} /> Summarise this document</button>
  if (data.isPending) return <Bones n={3} height={18} />
  if (data.isError) return <p className="small muted">{data.error.message}</p>
  const d = data.data
  const facts = Object.entries(d.entities).filter(([, v]) => v.length)
  return (
    <section className="stack">
      <h3>Key passages</h3>
      {d.summary.length ? <ul className="plainlist">{d.summary.map((s, i) => <li key={i} className="small">{s.text} <span className="faint">({s.locator})</span></li>)}</ul> : <p className="small muted">There is no readable text in this file.</p>}
      {!!facts.length && <dl className="facts">{facts.map(([k, v]) => <Fact key={k} name={k[0].toUpperCase() + k.slice(1)}>{v.join(', ')}</Fact>)}</dl>}
      {!!d.related.length && <div><h3>Related files</h3>{d.related.map((r) => <button key={r.id} className="nav" style={{ width: '100%' }} onClick={() => actions.open(r)}><Mark value={r.mark} size={20} /><span className="clip">{r.name}</span></button>)}</div>}
      <p className="small faint">Picked from the document’s own sentences on this server. Nothing was sent elsewhere.</p>
    </section>
  )
}

interface Comment { id: number; body: string; at: string; by: { id: number; name: string; me?: boolean } }
function Comments({ file }: { file: Details }) {
  const comments = useQuery({ queryKey: ['comments', file.id], queryFn: () => get<{ comments: Comment[] }>(`/files/${file.id}/comments`).then((r) => r.comments) })
  const me = useQuery<{ id: number } | null>({ queryKey: ['me'], enabled: false }).data
  const [text, setText] = useState('')
  const { busy, run, error } = useAction()
  const send = async (e?: FormEvent) => {
    e?.preventDefault()
    if (text.trim() && (await run(() => post(`/files/${file.id}/comments`, { body: text.trim() })))) {
      setText('')
      refresh('comments', 'activity')
    }
  }
  return (
    <>
      {comments.isPending ? <Bones n={2} /> : comments.data?.length ? (
        <ul className="stack" style={{ gap: 18 }}>
          {comments.data.map((c) => (
            <li key={c.id} className="row" style={{ alignItems: 'start' }}>
              <Avatar name={c.by.name} id={c.by.id} />
              <div className="said grow"><span className="small"><b>{c.by.name}</b> <span className="faint">{ago(c.at)}</span></span><p>{c.body}</p></div>
              {(me?.id === c.by.id || file.owner.me) && <button className="icon-btn" aria-label="Delete comment" onClick={() => del(`/comments/${c.id}`).then(() => refresh('comments'), fail)}><Trash2 size={15} /></button>}
            </li>
          ))}
        </ul>
      ) : <p className="muted small">No comments yet. Everyone with access to this file can see and add them.</p>}
      <form className="stack" onSubmit={send}>
        <textarea className="input" rows={3} maxLength={2000} value={text} onChange={(e) => setText(e.target.value)} placeholder="Write a comment" aria-label="Write a comment" onKeyDown={(e) => e.key === 'Enter' && (e.ctrlKey || e.metaKey) && send()} />
        {error && <p className="form-error">{error}</p>}
        <button className="btn primary" disabled={busy || !text.trim()}>Comment</button>
      </form>
    </>
  )
}

function History({ file }: { file: Details }) {
  const events = useQuery({ queryKey: ['activity', 'file', file.id], queryFn: () => get<{ events: Event[] }>(`/activity?file_id=${file.id}`).then((r) => r.events) })
  return (
    <>
      <section>
        <h3>Versions</h3>
        <ul className="plainlist">
          {file.versions.map((v) => (
            <li key={v.id} className="row">
              <Mark value={v.sha256.slice(0, 16)} size={30} />
              <div className="grow"><div>Version {v.number} {v.current && <span className="tag accent">Current</span>}</div><div className="small faint num clip">{size(v.size)}, {time(v.at)}{v.by && `, ${v.by}`}</div></div>
              {can(file.role, 'downloader') && <a className="icon-btn" aria-label={`Download version ${v.number}`} href={`/api/files/${file.id}/content?version=${v.id}`}><Download size={16} /></a>}
              {!v.current && can(file.role, 'editor') && <button className="icon-btn" aria-label={`Restore version ${v.number}`} title="Restore" onClick={() => post(`/files/${file.id}/versions/${v.id}/restore`).then(() => { refreshDrive(); toast(`Version ${v.number} is current again`, 'good') }, fail)}><RotateCcw size={16} /></button>}
            </li>
          ))}
        </ul>
      </section>
      <section>
        <h3>Activity</h3>
        {events.isPending ? <Bones n={3} height={30} /> : <ul className="plainlist">{events.data?.map((e) => <li key={e.id} className="small">{sentence(e, true)} <span className="faint">{ago(e.at)}</span></li>)}</ul>}
      </section>
    </>
  )
}
