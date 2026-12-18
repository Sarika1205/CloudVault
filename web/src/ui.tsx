/** Shared building blocks. */
import { useQuery } from '@tanstack/react-query'
import {
  Archive, AudioLines, Check, CircleAlert, CircleCheck, Code, File, FileText, Film, Image, Info, LoaderCircle, X, type LucideIcon,
} from 'lucide-react'
import { createContext, useContext, useEffect, useId, useLayoutEffect, useRef, useState, type FormEvent, type InputHTMLAttributes, type ReactNode } from 'react'
import { get, type Config, type FileItem, type Kind, type Me } from './api'
import { dropToast, toasts, useStore } from './stores'

export const useMe = () => useQuery({ queryKey: ['me'], queryFn: () => get<{ user: Me | null }>('/me').then((r) => r.user), staleTime: 60_000 })
export const useConfig = () => useQuery({ queryKey: ['config'], queryFn: () => get<Config>('/config'), staleTime: Infinity })

export function useTitle(title: string) {
  useEffect(() => {
    document.title = `${title} · CloudVault`
  }, [title])
}

// --- the mark: 64 bits of a file's SHA-256 drawn as broken rings. Same bytes, same mark. -----------

const RADII = [5, 8.5, 12, 15.5]
export function Mark({ value, size = 28, label }: { value: string; size?: number; label?: string }) {
  const bits = [...value.padEnd(16, '0')].flatMap((c) => [8, 4, 2, 1].map((b) => (parseInt(c, 16) & b ? 1 : 0)))
  const paths: string[] = []
  RADII.forEach((r, ring) => {
    const row = bits.slice(ring * 16, ring * 16 + 16)
    const point = (step: number) => {
      const t = ((step + ring * 0.5) / 16) * 2 * Math.PI - Math.PI / 2
      return `${(20 + r * Math.cos(t)).toFixed(2)} ${(20 + r * Math.sin(t)).toFixed(2)}`
    }
    if (row.every(Boolean)) {
      paths.push(`M${point(0)}A${r} ${r} 0 1 1 ${point(8)}A${r} ${r} 0 1 1 ${point(16)}`)
      return
    }
    for (let i = 0; i < 16; i++) {
      if (!row[i] || row[(i + 15) % 16]) continue
      let n = 1
      while (row[(i + n) % 16]) n++
      paths.push(`M${point(i + 0.12)}A${r} ${r} 0 ${n > 8 ? 1 : 0} 1 ${point(i + n - 0.4)}`)
    }
  })
  return (
    <svg className="mark" width={size} height={size} viewBox="0 0 40 40" role={label ? 'img' : undefined} aria-label={label} aria-hidden={label ? undefined : true}>
      {label && <title>{label}</title>}
      <path d={paths.join('')} fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" />
      <circle cx="20" cy="20" r="1.5" fill="currentColor" />
    </svg>
  )
}
export const Brand = ({ name }: { name?: string }) => (
  <>
    <img src="/icon.svg" width={28} height={28} alt="" /> {name ?? 'CloudVault'}
  </>
)

export const KIND_ICON: Record<Kind, LucideIcon> = { image: Image, video: Film, audio: AudioLines, document: FileText, archive: Archive, code: Code, other: File }
export function Thumb({ file, size = 20, named }: { file: Pick<FileItem, 'id' | 'kind' | 'name' | 'thumb' | 'version_id'>; size?: number; named?: boolean }) {
  const [broken, setBroken] = useState(false)
  if (file.thumb && !broken) return <img src={`/api/files/${file.id}/thumb?v=${file.version_id}`} alt="" loading="lazy" draggable={false} onError={() => setBroken(true)} />
  const Icon = KIND_ICON[file.kind]
  return (
    <span className="kindpic ph">
      <Icon size={size} strokeWidth={1.6} />
      {named && <span>{file.name.includes('.') ? file.name.split('.').pop()!.slice(0, 6) : 'file'}</span>}
    </span>
  )
}

const HUES = ['#5a3ff0', '#1d63c9', '#0c7f74', '#a8327a', '#b04a1d', '#5d7317']
export const Avatar = ({ name, id }: { name: string; id: number }) => (
  <span className="avatar" style={{ background: HUES[id % HUES.length] }} title={name} aria-hidden>
    {name.slice(0, 1).toUpperCase()}
  </span>
)

// --- states ---------------------------------------------------------------------------------------

export const Spinner = ({ size = 18 }: { size?: number }) => <LoaderCircle className="spin" size={size} aria-label="Loading" />
export const Bones = ({ n = 6, height = 52 }: { n?: number; height?: number }) => (
  <div className="stack" aria-busy="true" aria-label="Loading">
    {Array.from({ length: n }, (_, i) => <div key={i} className="bone" style={{ height }} />)}
  </div>
)
export function Empty({ title, children, actions, seed = '9c3e71f0a6d25b84' }: { title: string; children?: ReactNode; actions?: ReactNode; seed?: string }) {
  return (
    <div className="empty">
      <Mark value={seed} size={84} />
      <h2>{title}</h2>
      {children && <p>{children}</p>}
      {actions && <div className="row wrap">{actions}</div>}
    </div>
  )
}
export const Failed = ({ error, retry }: { error: unknown; retry?: () => void }) => (
  <Empty title="This didn’t load" actions={retry && <button className="btn" onClick={retry}>Try again</button>}>
    {error instanceof Error ? error.message : 'Something went wrong.'}
  </Empty>
)

// --- form pieces ----------------------------------------------------------------------------------

export function Field({ label, hint, error, ...input }: { label: string; hint?: ReactNode; error?: string } & InputHTMLAttributes<HTMLInputElement>) {
  const id = useId()
  return (
    <label className="field">
      <span>{label}</span>
      <input className="input" aria-invalid={!!error} aria-describedby={id} {...input} />
      <small id={id} className={error ? 'error' : ''} role={error ? 'alert' : undefined}>{error ?? hint}</small>
    </label>
  )
}
export function Switch({ label, hint, checked, onChange, disabled }: { label: string; hint?: ReactNode; checked: boolean; onChange: (v: boolean) => void; disabled?: boolean }) {
  return (
    <label className="switch">
      <span>
        <b style={{ fontWeight: 560 }}>{label}</b>
        {hint && <span className="small muted" style={{ display: 'block' }}>{hint}</span>}
      </span>
      <input type="checkbox" role="switch" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
    </label>
  )
}
export const Meter = ({ value, max }: { value: number; max: number }) => (
  <div className={`meter ${max && value / max > 0.95 ? 'full' : ''}`} role="progressbar" aria-valuenow={Math.round((value / (max || 1)) * 100)} aria-valuemin={0} aria-valuemax={100}>
    <i style={{ width: `${Math.min(100, (value / (max || 1)) * 100)}%` }} />
  </div>
)
/** Run an async action with a busy flag and an error message. */
export function useAction() {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const run = async (work: () => Promise<unknown>) => {
    setBusy(true)
    setError('')
    try {
      await work()
      return true
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Something went wrong.')
      return false
    } finally {
      setBusy(false)
    }
  }
  return { busy, error, run, setError }
}

// --- dialogs --------------------------------------------------------------------------------------

export function Dialog({ title, onClose, children, wide }: { title: string; onClose: () => void; children: ReactNode; wide?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null)
  const id = useId()
  useEffect(() => {
    const d = ref.current!
    if (!d.open) d.showModal()
    return () => d.close()
  }, [])
  return (
    <dialog ref={ref} className={`box ${wide ? 'wide' : ''}`} aria-labelledby={id} onCancel={(e) => { e.preventDefault(); onClose() }} onKeyDown={(e) => e.stopPropagation()} onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <header>
        <h2 id={id}>{title}</h2>
        <button className="icon-btn" aria-label="Close" onClick={onClose}><X size={18} /></button>
      </header>
      <div className="body">{children}</div>
    </dialog>
  )
}
interface Ask { title: string; text?: ReactNode; confirm: string; danger?: boolean; input?: { label: string; value?: string; type?: string; hint?: string }; run: (value: string) => Promise<unknown> | void }
const AskContext = createContext<(ask: Ask) => void>(() => {})
/** ``ask({title, confirm, run})`` opens a confirm or single-field dialog. */
export const useAsk = () => useContext(AskContext)
export function AskProvider({ children }: { children: ReactNode }) {
  const [ask, setAsk] = useState<Ask | null>(null)
  return (
    <AskContext value={setAsk}>
      {children}
      {ask && <AskDialog ask={ask} close={() => setAsk(null)} />}
    </AskContext>
  )
}
function AskDialog({ ask, close }: { ask: Ask; close: () => void }) {
  const [value, setValue] = useState(ask.input?.value ?? '')
  const { busy, error, run } = useAction()
  const input = useRef<HTMLInputElement>(null)
  useEffect(() => {
    const dot = value.lastIndexOf('.')
    input.current?.focus()
    input.current?.setSelectionRange?.(0, dot > 0 ? dot : value.length)
    // Only when the dialog opens.
  }, [])
  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (await run(async () => ask.run(value.trim()))) close()
  }
  return (
    <Dialog title={ask.title} onClose={close}>
      <form className="stack" onSubmit={submit}>
        {ask.text && <div className="muted">{ask.text}</div>}
        {ask.input && (
          <label className="field">
            <span>{ask.input.label}</span>
            <input ref={input} className="input" type={ask.input.type ?? 'text'} value={value} onChange={(e) => setValue(e.target.value)} required maxLength={255} />
            {ask.input.hint && <small>{ask.input.hint}</small>}
          </label>
        )}
        {error && <p className="form-error" role="alert">{error}</p>}
        <div className="actions">
          <button type="button" className="btn quiet" onClick={close}>Cancel</button>
          <button className={`btn primary ${ask.danger ? 'danger' : ''}`} disabled={busy || (!!ask.input && !value.trim())} autoFocus={!ask.input}>
            {busy && <Spinner size={16} />} {ask.confirm}
          </button>
        </div>
      </form>
    </Dialog>
  )
}

// --- menu -----------------------------------------------------------------------------------------

export type MenuEntry = { label: string; icon?: LucideIcon; run?: () => void; href?: string; danger?: boolean; checked?: boolean } | 'line' | false | null | undefined
export function Menu({ at, entries, onClose }: { at: { x: number; y: number }; entries: MenuEntry[]; onClose: () => void }) {
  const ref = useRef<HTMLDivElement>(null)
  const [pos, setPos] = useState(at)
  useLayoutEffect(() => {
    // The top layer keeps menus above dialogs and outside clipped or filtered parents.
    if (!ref.current!.matches(':popover-open')) ref.current!.showPopover()
    const box = ref.current!.getBoundingClientRect()
    setPos({ x: Math.max(8, Math.min(at.x, innerWidth - box.width - 8)), y: Math.max(8, Math.min(at.y, innerHeight - box.height - 8)) })
    ref.current!.querySelector<HTMLElement>('[role=menuitem]')?.focus()
  }, [at.x, at.y])
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null
    const away = (e: Event) => !ref.current?.contains(e.target as Node) && onClose()
    addEventListener('pointerdown', away, true)
    addEventListener('resize', onClose)
    return () => {
      removeEventListener('pointerdown', away, true)
      removeEventListener('resize', onClose)
      before?.isConnected && before.focus?.()
    }
  }, [])
  const key = (e: React.KeyboardEvent) => {
    e.stopPropagation()
    if (e.key === 'Escape' || e.key === 'Tab') return onClose()
    const items = [...ref.current!.querySelectorAll<HTMLElement>('[role=menuitem]')]
    const i = items.indexOf(document.activeElement as HTMLElement)
    const to = { ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: items.length - 1 }[e.key]
    if (to === undefined) return
    e.preventDefault()
    items[(to + items.length) % items.length]?.focus()
  }
  return (
    <div ref={ref} popover="manual" className="menu" role="menu" onClick={(e) => e.stopPropagation()} onDoubleClick={(e) => e.stopPropagation()} style={{ left: pos.x, top: pos.y }} onKeyDown={key} onContextMenu={(e) => e.preventDefault()}>
      {entries.filter((e): e is Exclude<MenuEntry, false | null | undefined> => !!e).map((e, i) => {
        if (e === 'line') return <hr key={i} />
        const inner = <>{e.icon && <e.icon size={17} />}<span className="clip grow">{e.label}</span>{e.checked && <Check size={16} />}</>
        return e.href
          ? <a key={i} role="menuitem" href={e.href} className={e.danger ? 'danger' : ''} onClick={onClose}>{inner}</a>
          : <button key={i} role="menuitem" className={e.danger ? 'danger' : ''} onClick={() => { onClose(); e.run?.() }}>{inner}</button>
      })}
    </div>
  )
}
export function MenuButton({ label, entries, children, className = 'icon-btn' }: { label: string; entries: () => MenuEntry[]; children: ReactNode; className?: string }) {
  const [at, setAt] = useState<{ x: number; y: number } | null>(null)
  return (
    <>
      <button
        className={className} aria-label={label} aria-haspopup="menu" aria-expanded={!!at}
        onClick={(e) => {
          e.stopPropagation()
          const b = e.currentTarget.getBoundingClientRect()
          setAt(at ? null : { x: b.left, y: b.bottom + 6 })
        }}
        onDoubleClick={(e) => e.stopPropagation()}
      >{children}</button>
      {at && <Menu at={at} entries={entries()} onClose={() => setAt(null)} />}
    </>
  )
}

export function Toasts() {
  const list = useStore(toasts)
  // A modal dialog covers everything else, so the toast layer joins the top layer through the popover API.
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const el = ref.current
    if (!el?.showPopover) return
    if (el.matches(':popover-open')) el.hidePopover()
    if (list.length) el.showPopover()
  }, [list])
  return (
    <div ref={ref} popover="manual" className="toasts-layer" style={{ background: 'none', border: 0, padding: 0, overflow: 'visible' }}>
      <div className="toasts" role="status" aria-live="polite">
        {list.map((t) => {
          const Icon = { good: CircleCheck, bad: CircleAlert, info: Info }[t.tone]
          return (
            <div key={t.id} className="toast">
              <Icon size={18} className={`t-${t.tone}`} />
              <span className="grow">{t.text}</span>
              {t.action && <button className="act" onClick={() => { t.action!.run(); dropToast(t.id) }}>{t.action.label}</button>}
              <button className="x" aria-label="Dismiss" onClick={() => dropToast(t.id)}><X size={16} /></button>
            </div>
          )
        })}
      </div>
    </div>
  )
}
export async function copyText(text: string) {
  await navigator.clipboard.writeText(text)
}
