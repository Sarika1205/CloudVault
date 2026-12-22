/** Pages without an account: landing, sign-in forms and shared links. */
import { useQuery } from '@tanstack/react-query'
import { ArrowRight, Ban, CloudUpload, Download, Eye, FileUp, Flag, Folder, Lock, X } from 'lucide-react'
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { ApiError, call, day, get, plural, post, queries, size, type FileItem, type FolderItem } from '../api'
import { addUploads, toast } from '../stores'
import { Dock } from '../shell'
import { Bones, Brand, Dialog, Empty, Failed, Field, Mark, Spinner, Thumb, useAction, useConfig, useTitle } from '../ui'
import { Preview } from './viewer'

// --- landing --------------------------------------------------------------------------------------

const hex = (b: ArrayBuffer) => [...new Uint8Array(b)].map((x) => x.toString(16).padStart(2, '0')).join('')
const hash = async (data: BufferSource) => hex(await crypto.subtle.digest('SHA-256', data))

/** The real fingerprinting, running in the visitor's browser. */
function Lab() {
  const [text, setText] = useState('beach.jpg')
  const [sum, setSum] = useState('9c3e71f0a6d25b84e1a7')
  const [from, setFrom] = useState('')
  const file = useRef<HTMLInputElement>(null)
  useEffect(() => {
    let current = true
    if (!from) hash(new TextEncoder().encode(text)).then((h) => current && setSum(h))
    return () => { current = false }
  }, [text, from])
  const read = async (f?: File) => {
    if (!f) return
    if (f.size > 200 * 1024 * 1024) return toast('Pick a file under 200 MB for this demo.')
    setSum(await hash(await f.arrayBuffer()))
    setFrom(f.name)
  }
  return (
    <div className="lab" onDragOver={(e) => e.preventDefault()} onDrop={(e) => { e.preventDefault(); e.stopPropagation(); read(e.dataTransfer.files[0]) }}>
      <Mark value={sum.slice(0, 16)} size={300} label="Mark drawn from the content below" />
      <p className="hash">{sum}</p>
      <label>{from ? `Mark of ${from}` : 'Type something and watch its mark change'}
        <input type="text" value={from ? '' : text} placeholder="Type something" onChange={(e) => { setFrom(''); setText(e.target.value) }} />
      </label>
      <button className="btn" onClick={() => file.current!.click()}><FileUp size={17} /> Try one of your files</button>
      <input ref={file} type="file" hidden onChange={(e) => read(e.target.files?.[0])} />
      <p className="hash" style={{ fontFamily: 'var(--sans)', fontSize: 13 }}>Runs in your browser. Nothing is uploaded.</p>
    </div>
  )
}
const Scene = ({ small }: { small?: boolean }) => (
  <svg viewBox={small ? '34 20 272 190' : '0 0 340 226'} role="img" aria-label={small ? 'The same beach picture, cropped and smaller' : 'Illustration of a beach at sunset'} style={small ? { filter: 'saturate(.8) contrast(.94)' } : undefined}>
    <defs><linearGradient id={small ? 's2' : 's1'} x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor="#4a3bbd" /><stop offset=".55" stopColor="#e0708c" /><stop offset="1" stopColor="#ffc27a" /></linearGradient></defs>
    <rect width="340" height="140" fill={`url(#${small ? 's2' : 's1'})`} /><circle cx="224" cy="112" r="27" fill="#fff1cf" />
    <path d="M0 128L58 84l46 34 34-22 62 40H0z" fill="#33297f" /><rect y="134" width="340" height="50" fill="#3c4fae" /><path d="M196 140h56M184 150h80M202 160h44M192 171h62" stroke="#ffd9a0" strokeWidth="3" strokeLinecap="round" />
    <path d="M0 178q80-16 170 0t170-4v52H0z" fill="#e9b98d" /><path d="M74 206l26-62 28 62z" fill="#fff" /><path d="M100 144l28 62h-14z" fill="#d6dbf5" /><path d="M66 206h70l-9 10H75z" fill="#7d2d4d" />
  </svg>
)

export function Landing() {
  const config = useConfig().data
  useTitle('Storage that knows your photos')
  return (
    <div className="land">
      <header className="out-top">
        <Link to="/" className="brand"><Brand name={config?.brand} /></Link>
        <nav className="row"><Link className="btn quiet" to="/login">Sign in</Link>{config?.registration !== false && <Link className="btn primary" to="/register">Create account</Link>}</nav>
      </header>
      <main>
        <section className="wide-in lead">
          <div>
            <h1>The drive that knows you saved it twice</h1>
            <p className="sub">Encrypted storage that compares what your photos and videos show, not what they are called. Find the copy WhatsApp shrank, keep the original, and get your space back.</p>
            <div className="row wrap">
              <Link className="btn primary big" to={config?.registration === false ? '/login' : '/register'}>{config?.registration === false ? 'Sign in' : `Start with ${config ? size(config.plans.free.quota) : 'free storage'}`} <ArrowRight size={18} /></Link>
              <a className="btn quiet big" href="#twins">See how it compares</a>
            </div>
          </div>
          <Lab />
        </section>
        <section className="band" id="twins">
          <div className="wide-in split">
            <div className="twins">
              <figure><Scene /><figcaption><span>IMG_2041.jpg</span><span className="good">Keep</span></figcaption></figure>
              <figure><Scene small /><figcaption><span className="clip">received_88.webp</span><span>Remove</span></figcaption></figure>
            </div>
            <div>
              <h2>Different file, same picture</h2>
              <p className="sub">Resized, recompressed, converted or cropped: the vault still recognises the shot. You compare the copies with a slider, at full zoom, and choose. Nothing is ever deleted for you.</p>
              <p className="small muted" style={{ marginTop: 16 }}>In our test with 45 photos it had not seen, it found 98% of altered copies and raised no false matches. Your photos may differ, which is why you always decide.</p>
            </div>
          </div>
        </section>
        <section className="band">
          <div className="wide-in split">
            <div>
              <h2>Only the new parts take up space</h2>
              <p className="sub">Files are cut where their content changes, not at fixed sizes. Save an edited version of a large file and only the pieces that changed are stored. The rest is shared.</p>
            </div>
            <div className="layers">
              <div><div className="strata" aria-hidden>{[5, 3, 6, 4, 7, 5].map((n, i) => <i key={i} style={{ flexGrow: n }} />)}</div><small>Monday’s version</small></div>
              <div><div className="strata" aria-hidden>{[5, 3, 2, 4, 7, 5].map((n, i) => <i key={i} className={i === 2 ? '' : 'shared'} style={{ flexGrow: n }} />)}</div><small>Tuesday’s version: one new piece, the rest shared</small></div>
            </div>
          </div>
        </section>
        <section className="band">
          <div className="wide-in">
            <h2>Built to be trusted with originals</h2>
            <div className="facts-list">
              <div><h3>Encrypted before it is stored</h3><p>Every piece is sealed with AES-256-GCM and a key of its own. The storage provider only holds unreadable data.</p></div>
              <div><h3>Check any file, any time</h3><p>One click re-reads a file from storage and proves each byte still matches what you uploaded.</p></div>
              <div><h3>Uploads that survive bad Wi-Fi</h3><p>Pause, lose the connection or close the laptop. The upload continues from the part it reached.</p></div>
              <div><h3>Live on every device</h3><p>Uploads, shares and comments appear everywhere at once, and you can see who is in a folder with you.</p></div>
              <div><h3>Ask your documents</h3><p>Get answers quoted from your own files with the page they came from, worked out on the server you use.</p></div>
              <div><h3>Links on your terms</h3><p>Add a password and an end date, or make a link that only collects files and shows nothing inside.</p></div>
            </div>
          </div>
        </section>
      </main>
      <footer className="foot"><div className="wide-in row between wrap"><span>{config?.brand ?? 'CloudVault'}</span><span>You can export everything at any time.</span></div></footer>
    </div>
  )
}

// --- accounts -------------------------------------------------------------------------------------

function AuthPage({ title, children }: { title: string; children: ReactNode }) {
  useTitle(title)
  const config = useConfig().data
  return (
    <div className="auth">
      <div className="form"><div className="card">
        <Link to="/" className="brand"><Brand name={config?.brand} /></Link>
        <h1>{title}</h1>{children}
      </div></div>
      <aside className="art"><Mark value="b7e153c90fd2a864" size={330} /><p>Every file gets a mark drawn from its contents. Same bytes, same mark.</p></aside>
    </div>
  )
}
const signedIn = async () => {
  await queries.invalidateQueries({ queryKey: ['me'] })
}
const safeNext = (next: string | null) => (next && /^\/(?![/\\])/.test(next) ? next : '/')

export function LoginPage() {
  const [form, setForm] = useState({ login: '', password: '', code: '' })
  const [step, setStep] = useState(false)
  const { busy, error, run, setError } = useAction()
  const [params] = useSearchParams()
  const navigate = useNavigate()
  const config = useConfig().data
  const submit = (e: FormEvent) => {
    e.preventDefault()
    run(async () => {
      try {
        await post('/auth/login', { ...form, code: form.code || null })
      } catch (err) {
        if (err instanceof ApiError && err.code === 'mfa_required') {
          setStep(true)
          return setError('')
        }
        throw err
      }
      await signedIn()
      navigate(safeNext(params.get('next')), { replace: true })
    })
  }
  return (
    <AuthPage title={step ? 'Enter your code' : 'Sign in'}>
      <form onSubmit={submit}>
        {step ? <Field label="Code from your authenticator app" hint="Or one of your recovery codes" autoComplete="one-time-code" autoFocus required value={form.code} onChange={(e) => setForm({ ...form, code: e.target.value })} /> : (
          <>
            <Field label="Email or username" autoComplete="username" autoFocus required value={form.login} onChange={(e) => setForm({ ...form, login: e.target.value })} />
            <Field label="Password" type="password" autoComplete="current-password" required value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} />
          </>
        )}
        {error && <p className="form-error" role="alert">{error}</p>}
        <button className="btn primary big" disabled={busy}>{busy && <Spinner />} {step ? 'Confirm' : 'Sign in'}</button>
      </form>
      {step ? <button className="btn quiet" onClick={() => { setStep(false); setForm({ ...form, code: '' }) }}>Back</button> : (
        <div className="row between small">{config?.registration !== false ? <Link to="/register">Create an account</Link> : <span />}{config?.mail && <Link to="/forgot">Forgot password?</Link>}</div>
      )}
    </AuthPage>
  )
}
export function RegisterPage() {
  const [form, setForm] = useState({ username: '', email: '', password: '' })
  const { busy, error, run } = useAction()
  const navigate = useNavigate()
  const submit = (e: FormEvent) => {
    e.preventDefault()
    run(async () => {
      await post('/auth/register', form)
      await signedIn()
      navigate('/', { replace: true })
    })
  }
  return (
    <AuthPage title="Create your account">
      <form onSubmit={submit}>
        <Field label="Username" hint="People can share with you by this name" autoComplete="username" autoFocus required minLength={3} maxLength={30} value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} />
        <Field label="Email" type="email" autoComplete="email" required value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} />
        <Field label="Password" type="password" hint="At least 10 characters. A short sentence works well." autoComplete="new-password" required minLength={10} value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} />
        {error && <p className="form-error" role="alert">{error}</p>}
        <button className="btn primary big" disabled={busy}>{busy && <Spinner />} Create account</button>
      </form>
      <p className="small">Already have an account? <Link to="/login">Sign in</Link></p>
    </AuthPage>
  )
}
export function ForgotPage() {
  const [email, setEmail] = useState('')
  const [sent, setSent] = useState(false)
  const { busy, error, run } = useAction()
  return (
    <AuthPage title="Reset your password">
      {sent ? <p className="muted" role="status">If an account uses {email}, a message with a reset link is on its way. The link works for a limited time.</p> : (
        <form onSubmit={(e) => { e.preventDefault(); run(() => post('/auth/forgot', { email })).then((ok) => ok && setSent(true)) }}>
          <Field label="Email" type="email" autoComplete="email" required autoFocus value={email} onChange={(e) => setEmail(e.target.value)} />
          {error && <p className="form-error" role="alert">{error}</p>}
          <button className="btn primary big" disabled={busy}>Send reset link</button>
        </form>
      )}
      <Link className="small" to="/login">Back to sign in</Link>
    </AuthPage>
  )
}
/** Tokens travel after the # so they never reach server logs. */
export function ResetPage() {
  const [password, setPassword] = useState('')
  const { busy, error, run } = useAction()
  const navigate = useNavigate()
  return (
    <AuthPage title="Choose a new password">
      <form onSubmit={(e) => { e.preventDefault(); run(() => post('/auth/reset', { token: location.hash.slice(1), password })).then((ok) => { if (ok) { toast('Password changed. Sign in with the new one.', 'good'); navigate('/login') } }) }}>
        <Field label="New password" type="password" hint="At least 10 characters. Your other devices are signed out." autoComplete="new-password" minLength={10} required autoFocus value={password} onChange={(e) => setPassword(e.target.value)} />
        {error && <p className="form-error" role="alert">{error}</p>}
        <button className="btn primary big" disabled={busy}>Change password</button>
      </form>
    </AuthPage>
  )
}
export function VerifyPage() {
  const [state, setState] = useState<'busy' | 'done' | string>('busy')
  const once = useRef(false)
  useEffect(() => {
    if (once.current) return
    once.current = true
    post('/auth/verify', { token: location.hash.slice(1) }).then(() => { setState('done'); signedIn() }, (e) => setState(e.message))
  }, [])
  return (
    <AuthPage title={state === 'busy' ? 'Confirming your email' : state === 'done' ? 'Email confirmed' : 'This link didn’t work'}>
      {state === 'busy' ? <Spinner size={26} /> : <p className="muted">{state === 'done' ? 'Thank you. Anything people shared with this address is now in your account.' : state}</p>}
      {state !== 'busy' && <Link className="btn primary" to="/">Continue</Link>}
    </AuthPage>
  )
}

// --- public link ----------------------------------------------------------------------------------

interface Shared { owner: string; name: string; permission: 'view' | 'download' | 'edit' | 'drop'; expires_at: string | null; type: 'file' | 'folder'; files: FileItem[]; folders: FolderItem[]; crumbs: { id: number; name: string }[]; max_upload: number }
export function LinkPage() {
  const { token } = useParams()
  const base = `/s/${token}`
  const [folder, setFolder] = useState<number | null>(null)
  const [open, setOpen] = useState<FileItem | null>(null)
  const [report, setReport] = useState(false)
  const [over, setOver] = useState(false)
  const input = useRef<HTMLInputElement>(null)
  const data = useQuery({ queryKey: ['link', token, folder], queryFn: () => get<Shared>(`${base}${folder ? `?folder=${folder}` : ''}`), placeholderData: (old) => old })
  const d = data.data
  useTitle(d?.name ?? 'Shared with you')
  const code = data.error instanceof ApiError ? data.error.code : ''
  const loads = d && d.permission !== 'view' && d.permission !== 'drop'
  const accepts = d && d.type === 'folder' && (d.permission === 'edit' || d.permission === 'drop')
  const upload = (files: File[]) => addUploads(files, d!.permission === 'edit' ? folder : null, { base, max: d!.max_upload, after: () => data.refetch() })
  const src = (f: FileItem) => `/api${base}/files/${f.id}`
  return (
    <div className="public">
      <header className="out-top"><Link to="/" className="brand"><Brand /></Link>{d && <button className="btn quiet tiny" onClick={() => setReport(true)}><Flag size={15} /> Report</button>}</header>
      <div className="sheet"><main className="content">
        {data.isPending ? <Bones n={4} /> : code === 'link_password' ? <Unlock base={base} done={() => data.refetch()} /> : code === 'link_gone' ? (
          <div className="empty"><Ban size={40} className="faint" /><h2>This link doesn’t work</h2><p>It may have expired, or the owner turned it off. Ask them for a new one.</p></div>
        ) : data.isError || !d ? <Failed error={data.error} retry={() => data.refetch()} /> : (
          <>
            <div className="page-head">
              <div style={{ minWidth: 0 }}>
                <h1 style={{ overflowWrap: 'anywhere' }}>{d.crumbs.at(-1)?.name ?? d.name}</h1>
                <p>{d.permission === 'drop' ? `${d.owner} asked for files. Only they can see what you add.` : `Shared by ${d.owner}`}{d.expires_at && `, available until ${day(d.expires_at)}`}</p>
                {d.crumbs.length > 1 && <nav className="row small wrap" aria-label="Folder path">{d.crumbs.slice(0, -1).map((c) => <button key={c.id} className="btn quiet tiny" onClick={() => setFolder(c.id)}>{c.name} /</button>)}</nav>}
              </div>
              <div className="row">
                {accepts && d.permission === 'edit' && <button className="btn" onClick={() => input.current!.click()}><CloudUpload size={17} /> Add files</button>}
                {loads && d.type === 'folder' && d.files.length + d.folders.length > 0 && <a className="btn primary" href={`/api${base}/download${folder ? `?folder=${folder}` : ''}`}><Download size={17} /> Download all</a>}
                {loads && d.type === 'file' && <a className="btn primary" href={`${src(d.files[0])}/content`}><Download size={17} /> Download</a>}
              </div>
            </div>
            {accepts && <input ref={input} type="file" multiple hidden onChange={(e) => { upload([...(e.target.files ?? [])]); e.target.value = '' }} />}
            {d.permission === 'drop' ? (
              <div className={`dropzone ${over ? 'over' : ''}`} onDragOver={(e) => { e.preventDefault(); setOver(true) }} onDragLeave={() => setOver(false)} onDrop={(e) => { e.preventDefault(); setOver(false); upload([...e.dataTransfer.files]) }}>
                <CloudUpload size={38} className="faint" /><h2>Drop files here</h2><p className="muted">Up to {size(d.max_upload)} each</p>
                <button className="btn primary big" onClick={() => input.current!.click()}>Choose files</button>
              </div>
            ) : d.type === 'file' ? (
              <div style={{ height: '68vh', background: '#090b1a', color: '#eceefb', borderRadius: 14, overflow: 'hidden' }}><div className="stage" style={{ padding: 12, height: '100%' }}><Preview file={d.files[0]} base={src(d.files[0])} /></div></div>
            ) : d.files.length + d.folders.length === 0 ? <Empty title="This folder is empty" /> : (
              <>
                {!!d.folders.length && <div className="folders">{d.folders.map((f) => <button key={f.id} className="folder" onClick={() => setFolder(f.id)}><Folder size={20} /><span className="clip grow">{f.name}</span></button>)}</div>}
                <div className="tiles">{d.files.map((f) => (
                  <div key={f.id} className="tile">
                    <button style={{ display: 'block', width: '100%' }} onClick={() => setOpen(f)} aria-label={`Open ${f.name}`}><div className="pic"><LinkThumb f={f} src={src(f)} /></div></button>
                    <div className="cap"><div className="grow"><div className="clip" title={f.name}>{f.name}</div><div className="small faint num">{size(f.size)}</div></div>
                      {loads ? <a className="icon-btn" href={`${src(f)}/content`} aria-label={`Download ${f.name}`}><Download size={17} /></a> : <Eye size={17} className="faint" aria-label="View only" />}
                    </div>
                  </div>
                ))}</div>
                <p className="small faint num" style={{ marginTop: 18 }}>{plural(d.files.length, 'file')}</p>
              </>
            )}
          </>
        )}
      </main></div>
      {open && <LinkViewer file={open} base={src(open)} download={loads ? () => location.assign(`${src(open)}/content`) : undefined} close={() => setOpen(null)} />}
      {report && <ReportBox base={base} close={() => setReport(false)} />}
      <Dock />
    </div>
  )
}
const LinkThumb = ({ f, src }: { f: FileItem; src: string }) => (f.thumb ? <img src={`${src}/thumb`} alt="" loading="lazy" /> : <Thumb file={f} size={32} named />)
function LinkViewer({ file, base, download, close }: { file: FileItem; base: string; download?: () => void; close: () => void }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    ref.current!.showModal()
  }, [])
  return (
    <dialog ref={ref} className="viewer" aria-label={file.name} onClose={close}>
      <div className="frame"><div className="bar"><button className="icon-btn" aria-label="Close preview" onClick={close}><X size={20} /></button><b className="clip grow">{file.name}</b>{download && <button className="icon-btn" aria-label="Download" onClick={download}><Download size={18} /></button>}</div>
        <div className="stage"><Preview file={file} base={base} download={download} /></div></div>
    </dialog>
  )
}
function Unlock({ base, done }: { base: string; done: () => void }) {
  const [password, setPassword] = useState('')
  const { busy, error, run } = useAction()
  return (
    <form className="empty" onSubmit={(e) => { e.preventDefault(); run(() => post(`${base}/unlock`, { password })).then((ok) => ok && done()) }}>
      <Lock size={38} className="faint" /><h2>This link has a password</h2>
      <div style={{ width: 'min(320px, 100%)', textAlign: 'left' }} className="stack">
        <Field label="Password" type="password" autoFocus required value={password} onChange={(e) => setPassword(e.target.value)} error={error} />
        <button className="btn primary" disabled={busy}>Open</button>
      </div>
    </form>
  )
}
function ReportBox({ base, close }: { base: string; close: () => void }) {
  const [reason, setReason] = useState('malware')
  const [details, setDetails] = useState('')
  const { busy, error, run } = useAction()
  return (
    <Dialog title="Report this link" onClose={close}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); run(() => call('POST', `${base}/report`, { reason, details })).then((ok) => { if (ok) { toast('Thank you. An administrator will look at it.', 'good'); close() } }) }}>
        <label className="field"><span>What is wrong?</span><select className="input" value={reason} onChange={(e) => setReason(e.target.value)}><option value="malware">Harmful software</option><option value="illegal">Illegal content</option><option value="privacy">It shows private information</option><option value="other">Something else</option></select></label>
        <label className="field"><span>Details (optional)</span><textarea className="input" rows={3} maxLength={1000} value={details} onChange={(e) => setDetails(e.target.value)} /></label>
        {error && <p className="form-error">{error}</p>}
        <div className="actions"><button type="button" className="btn quiet" onClick={close}>Cancel</button><button className="btn primary" disabled={busy}>Send report</button></div>
      </form>
    </Dialog>
  )
}

