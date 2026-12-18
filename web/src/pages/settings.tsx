/** Profile, security, privacy and plan. */
import { useQuery } from '@tanstack/react-query'
import { Check, Download, EyeOff, Monitor, ShieldCheck, UserRound, Wallet } from 'lucide-react'
import { useState, type FormEvent } from 'react'
import { NavLink, useNavigate, useParams } from 'react-router-dom'
import { ago, call, del, get, KIND_LABEL, patch, plural, post, queries, refresh, refreshDrive, size, time, type Insights, type Kind, type Plan } from '../api'
import { fail, setTheme, theme, toast, useStore } from '../stores'
import { Bones, copyText, Dialog, Failed, Field, Meter, Switch, useAction, useConfig, useMe, useTitle } from '../ui'

const TABS = [['profile', 'Profile', UserRound], ['security', 'Security', ShieldCheck], ['privacy', 'Privacy and data', EyeOff], ['plan', 'Plan', Wallet]] as const
export function SettingsPage() {
  const tab = useParams().tab ?? 'profile'
  useTitle('Settings')
  return (
    <>
      <div className="page-head"><h1>Settings</h1></div>
      <div className="settings" style={tab === 'plan' ? { gridTemplateColumns: undefined } : undefined}>
        <nav aria-label="Settings">{TABS.map(([id, label, Icon]) => <NavLink key={id} className="nav" to={`/settings/${id}`}><Icon size={17} /> {label}</NavLink>)}</nav>
        <div>{tab === 'security' ? <Security /> : tab === 'privacy' ? <Privacy /> : tab === 'plan' ? <PlanTab /> : <Profile />}</div>
      </div>
    </>
  )
}
const Block = ({ title, text, children }: { title: string; text?: React.ReactNode; children?: React.ReactNode }) => <section className="block"><h2>{title}</h2>{text && <p>{text}</p>}{children}</section>

function Profile() {
  const me = useMe().data!
  const [name, setName] = useState(me.display_name)
  const mode = useStore(theme)
  const { busy, error, run } = useAction()
  return (
    <>
      <Block title="Profile" text="Your name is shown to people you share with.">
        <form className="stack" style={{ maxWidth: 400, marginTop: 14 }} onSubmit={(e) => { e.preventDefault(); run(async () => { await patch('/me', { display_name: name }); refresh('me'); toast('Saved', 'good') }) }}>
          <Field label="Name" value={name} maxLength={80} placeholder={me.username} onChange={(e) => setName(e.target.value)} autoComplete="name" />
          <dl className="facts"><dt>Username</dt><dd>@{me.username}</dd><dt>Email</dt><dd>{me.email} {me.email_verified ? <span className="tag good">Confirmed</span> : <span className="tag warn">Not confirmed</span>}</dd></dl>
          {error && <p className="form-error">{error}</p>}
          <button className="btn primary" style={{ justifySelf: 'start' }} disabled={busy || name === me.display_name}>Save</button>
        </form>
      </Block>
      <Block title="Appearance">
        <div className="seg" role="group" aria-label="Theme" style={{ marginTop: 10 }}>{(['system', 'light', 'dark'] as const).map((t) => <button key={t} aria-pressed={mode === t} onClick={() => setTheme(t)}>{{ system: 'Match device', light: 'Light', dark: 'Dark' }[t]}</button>)}</div>
      </Block>
    </>
  )
}

// --- security -------------------------------------------------------------------------------------

interface Safety { sessions: { id: number; agent: string; ip: string; created_at: string; last_seen_at: string; current: boolean }[]; events: { id: number; action: string; ip: string; at: string }[]; recovery_left: number }
const EVENTS: Record<string, string> = {
  login: 'Signed in', 'login.locked': 'Sign-in locked after wrong passwords', 'account.created': 'Account created', 'settings.changed': 'Settings changed', 'email.verified': 'Email confirmed', 'password.reset': 'Password reset by email',
  'password.changed': 'Password changed', 'session.revoked': 'A device was signed out', 'session.revoked_all': 'All other devices were signed out', 'mfa.enabled': 'Two-step sign-in turned on', 'mfa.disabled': 'Two-step sign-in turned off', export: 'Everything exported', 'plan.activated': 'Plan activated',
}
export function device(agent: string) {
  const browser = /Edg\//.test(agent) ? 'Edge' : /OPR\//.test(agent) ? 'Opera' : /Firefox\//.test(agent) ? 'Firefox' : /Chrome\//.test(agent) ? 'Chrome' : /Safari\//.test(agent) ? 'Safari' : 'Unknown browser'
  const system = /Android/.test(agent) ? 'Android' : /iPhone|iPad/.test(agent) ? 'iOS' : /Windows/.test(agent) ? 'Windows' : /Mac OS/.test(agent) ? 'macOS' : /Linux/.test(agent) ? 'Linux' : ''
  return system ? `${browser} on ${system}` : browser
}
function Security() {
  const me = useMe().data!
  const data = useQuery({ queryKey: ['security'], queryFn: () => get<Safety>('/security') })
  const [box, setBox] = useState<'on' | 'off' | null>(null)
  const [form, setForm] = useState({ current: '', password: '' })
  const change = useAction()
  const submit = (e: FormEvent) => {
    e.preventDefault()
    change.run(async () => {
      await post('/security/password', form)
      setForm({ current: '', password: '' })
      refresh('security')
      toast('Password changed. Other devices were signed out.', 'good')
    })
  }
  return (
    <>
      <Block title="Two-step sign-in" text="Ask for a code from an app on your phone as well as your password.">
        <div className="row wrap">{me.mfa ? <><span className="tag good">On</span>{data.data && <span className="small muted">{plural(data.data.recovery_left, 'recovery code')} left</span>}<button className="btn" onClick={() => setBox('off')}>Turn off</button></> : <button className="btn primary" onClick={() => setBox('on')}>Turn on</button>}</div>
      </Block>
      <Block title="Password">
        <form className="stack" style={{ maxWidth: 400, marginTop: 12 }} onSubmit={submit}>
          <input type="text" hidden autoComplete="username" value={me.username} readOnly />
          <Field label="Current password" type="password" autoComplete="current-password" required value={form.current} onChange={(e) => setForm({ ...form, current: e.target.value })} />
          <Field label="New password" type="password" autoComplete="new-password" minLength={10} required hint="At least 10 characters" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} />
          {change.error && <p className="form-error" role="alert">{change.error}</p>}
          <button className="btn" style={{ justifySelf: 'start' }} disabled={change.busy}>Change password</button>
        </form>
      </Block>
      <Block title="Signed-in devices">
        {data.isPending ? <Bones n={2} /> : data.isError ? <Failed error={data.error} /> : (
          <>
            <ul className="plainlist">{data.data.sessions.map((s) => (
              <li key={s.id} className="row"><Monitor size={19} className="faint" /><div className="grow"><div>{device(s.agent)} {s.current && <span className="tag accent">This device</span>}</div><div className="small faint num">{s.ip}, active {ago(s.last_seen_at)}</div></div>
                {!s.current && <button className="btn tiny" onClick={() => del(`/security/sessions/${s.id}`).then(() => refresh('security'), fail)}>Sign out</button>}</li>
            ))}</ul>
            {data.data.sessions.length > 1 && <button className="btn" onClick={() => del('/security/sessions').then(() => { refresh('security'); toast('All other devices signed out', 'good') }, fail)}>Sign out all other devices</button>}
          </>
        )}
      </Block>
      {!!data.data?.events.length && <Block title="Security history"><ul className="plainlist">{data.data.events.slice(0, 12).map((e) => <li key={e.id} className="row between small"><span>{EVENTS[e.action] ?? e.action}</span><span className="faint num">{e.ip && `${e.ip}, `}{time(e.at)}</span></li>)}</ul></Block>}
      {box === 'on' && <MfaOn close={() => setBox(null)} />}
      {box === 'off' && <MfaOff close={() => setBox(null)} />}
    </>
  )
}
function MfaOn({ close }: { close: () => void }) {
  const [password, setPassword] = useState('')
  const [setup, setSetup] = useState<{ uri: string; qr: string } | null>(null)
  const [code, setCode] = useState('')
  const [codes, setCodes] = useState<string[]>([])
  const { busy, error, run } = useAction()
  const secret = setup ? new URL(setup.uri).searchParams.get('secret') : ''
  const done = () => { refresh('me', 'security'); close() }
  return (
    <Dialog title="Turn on two-step sign-in" onClose={codes.length ? done : close}>
      {codes.length ? (
        <div className="stack">
          <p>It’s on. Save these recovery codes somewhere safe: each one signs you in once if you lose your phone. They are not shown again.</p>
          <div className="codes">{codes.map((c) => <span key={c}>{c}</span>)}</div>
          <div className="actions"><button className="btn" onClick={() => copyText(codes.join('\n')).then(() => toast('Copied', 'good'), fail)}>Copy codes</button><button className="btn primary" onClick={done}>I saved them</button></div>
        </div>
      ) : setup ? (
        <form className="stack" onSubmit={(e) => { e.preventDefault(); run(async () => setCodes((await post<{ recovery_codes: string[] }>('/security/mfa/enable', { code })).recovery_codes)) }}>
          <p>Scan this with an authenticator app, then type the code it shows.</p>
          <img src={setup.qr} alt="QR code for your authenticator app" width={210} height={210} style={{ margin: '0 auto', background: '#fff', borderRadius: 12 }} />
          <p className="small muted">Can’t scan? Enter this key: <span className="mono" style={{ overflowWrap: 'anywhere' }}>{secret}</span></p>
          <Field label="Code" inputMode="numeric" autoComplete="one-time-code" required autoFocus value={code} onChange={(e) => setCode(e.target.value)} error={error} />
          <div className="actions"><button className="btn primary" disabled={busy}>Turn on</button></div>
        </form>
      ) : (
        <form className="stack" onSubmit={(e) => { e.preventDefault(); run(async () => setSetup(await post('/security/mfa/start', { password }))) }}>
          <Field label="Your password" type="password" autoComplete="current-password" required autoFocus value={password} onChange={(e) => setPassword(e.target.value)} error={error} />
          <div className="actions"><button className="btn primary" disabled={busy}>Continue</button></div>
        </form>
      )}
    </Dialog>
  )
}
function MfaOff({ close }: { close: () => void }) {
  const [form, setForm] = useState({ password: '', code: '' })
  const { busy, error, run } = useAction()
  return (
    <Dialog title="Turn off two-step sign-in" onClose={close}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); run(() => post('/security/mfa/disable', form)).then((ok) => { if (ok) { refresh('me', 'security'); close() } }) }}>
        <Field label="Your password" type="password" autoComplete="current-password" required autoFocus value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} />
        <Field label="Code or recovery code" autoComplete="one-time-code" required value={form.code} onChange={(e) => setForm({ ...form, code: e.target.value })} />
        {error && <p className="form-error" role="alert">{error}</p>}
        <div className="actions"><button className="btn primary danger" disabled={busy}>Turn off</button></div>
      </form>
    </Dialog>
  )
}

// --- privacy --------------------------------------------------------------------------------------

function Privacy() {
  const me = useMe().data!
  const config = useConfig().data
  const [leaving, setLeaving] = useState(false)
  const set = (change: Partial<typeof me.settings>) => patch('/me', { settings: change }).then(() => { refresh('me'); refreshDrive() }, fail)
  const skip = me.settings.scan_skip_kinds ?? []
  return (
    <>
      <Block title="What the vault may look at">
        <Switch label="Compare photos and videos" hint="Needed to find duplicates. Turning it off deletes the stored picture fingerprints." checked={me.settings.scan_media} onChange={(v) => set({ scan_media: v })} />
        <Switch label="Read text in documents" hint="Needed for the assistant. Turning it off deletes the text index." checked={me.settings.index_text} onChange={(v) => set({ index_text: v })} />
        <Switch label="Let an outside AI write answers" disabled={!config?.ai} hint={config?.ai ? `Sends your question and the matching passages to ${config.ai}. Off, the assistant quotes your documents on this server only.` : 'No AI provider is set up on this server, so nothing can be sent.'} checked={!!config?.ai && me.settings.ai_external} onChange={(v) => set({ ai_external: v })} />
      </Block>
      <Block title="Duplicate scan" text="Leave some kinds of file out. To leave out one folder, use its menu in My Drive.">
        <div className="tools">{(['image', 'video', 'audio', 'document', 'archive', 'code', 'other'] as Kind[]).map((k) => <button key={k} className="chip" aria-pressed={!skip.includes(k)} onClick={() => set({ scan_skip_kinds: skip.includes(k) ? skip.filter((x) => x !== k) : [...skip, k] })}>{!skip.includes(k) && <Check size={14} />}{KIND_LABEL[k]}</button>)}</div>
      </Block>
      <Block title="Take your files with you" text="Download every folder and file as one zip archive."><a className="btn" href="/api/download?everything=1"><Download size={17} /> Export everything</a></Block>
      <Block title="Delete account" text="Erases your files, shares and links for good."><button className="btn danger" onClick={() => setLeaving(true)}>Delete my account</button></Block>
      {leaving && <Leave username={me.username} close={() => setLeaving(false)} />}
    </>
  )
}
function Leave({ username, close }: { username: string; close: () => void }) {
  const [form, setForm] = useState({ password: '', confirm: '' })
  const { busy, error, run } = useAction()
  return (
    <Dialog title="Delete your account?" onClose={close}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); run(() => post('/me/delete', form)).then((ok) => { if (ok) { queries.clear(); location.assign('/') } }) }}>
        <p className="muted">All your files are erased and everyone you shared with loses access. This cannot be undone.</p>
        <Field label="Your password" type="password" autoComplete="current-password" required value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} />
        <Field label={`Type ${username} to confirm`} autoComplete="off" required value={form.confirm} onChange={(e) => setForm({ ...form, confirm: e.target.value })} />
        {error && <p className="form-error" role="alert">{error}</p>}
        <div className="actions"><button type="button" className="btn quiet" onClick={close}>Cancel</button><button className="btn primary danger" disabled={busy || form.confirm !== username}>Delete everything</button></div>
      </form>
    </Dialog>
  )
}

// --- plan -----------------------------------------------------------------------------------------

declare global {
  interface Window { Razorpay?: new (o: object) => { open: () => void } }
}
const razorpay = () =>
  new Promise<void>((ok, no) => {
    if (window.Razorpay) return ok()
    document.head.append(Object.assign(document.createElement('script'), { src: 'https://checkout.razorpay.com/v1/checkout.js', onload: () => ok(), onerror: () => no(new Error('The payment page did not load. Try again.')) }))
  })
function PlanTab() {
  const me = useMe().data!
  const config = useConfig().data
  const used = useQuery({ queryKey: ['insights'], queryFn: () => get<Insights>('/insights') }).data
  const { busy, error, run } = useAction()
  const navigate = useNavigate()
  const buy = (id: string) =>
    run(async () => {
      const order = await call<{ order: string; key: string; amount: number }>('POST', '/billing/order', { plan: id })
      await razorpay()
      new window.Razorpay!({
        key: order.key, order_id: order.order, amount: order.amount, currency: 'INR', name: config!.brand, description: config!.plans[id].name, prefill: { email: me.email },
        handler: (r: { razorpay_order_id: string; razorpay_payment_id: string; razorpay_signature: string }) =>
          post('/billing/confirm', { order: r.razorpay_order_id, payment: r.razorpay_payment_id, signature: r.razorpay_signature }).then(() => { refresh('me', 'insights'); toast('Your plan is active', 'good'); navigate('/') }, fail),
      }).open()
    })
  return (
    <>
      <Block title={`You are on ${me.plan_name}`}>
        {used ? <div className="stack" style={{ marginTop: 14 }}><Meter value={used.logical} max={used.quota} /><p className="num muted" style={{ margin: 0 }}>{size(used.logical)} of {size(used.quota)} used</p></div> : <Bones n={1} height={30} />}
      </Block>
      <Block title="Plans" text={config?.payments ? 'Plans last 30 days and do not renew on their own.' : 'Payments are not set up on this server. An administrator can change your plan.'}>
        <div className="plans">{config && Object.entries(config.plans).map(([id, p]: [string, Plan]) => (
          <div key={id} className={`plan ${me.plan === id ? 'mine' : ''}`}>
            <h3>{p.name}</h3><div><b className="num">{p.price ? `₹${(p.price / 100).toLocaleString('en-IN')}` : '₹0'}</b>{p.price > 0 && <span className="small muted"> for 30 days</span>}</div>
            <ul><li className="num">{size(p.quota)} storage</li><li className="num">{p.teams ? plural(p.teams, 'team') : 'No teams'}</li><li className="num">{plural(p.links, 'active link')}</li></ul>
            {me.plan === id ? <span className="tag accent" style={{ justifySelf: 'start' }}>Your plan</span> : p.price > 0 && config.payments && <button className="btn" disabled={busy} onClick={() => buy(id)}>Choose {p.name}</button>}
          </div>
        ))}</div>
        {error && <p className="form-error">{error}</p>}
      </Block>
    </>
  )
}
