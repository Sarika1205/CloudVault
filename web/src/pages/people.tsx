/** Teams and administration. */
import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { CircleAlert, CircleCheck, FolderOpen, LogOut, Trash2, UserPlus, Users } from 'lucide-react'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { ago, call, del, get, patch, plural, post, refresh, refreshDrive, size, time } from '../api'
import { fail, toast } from '../stores'
import { Avatar, Bones, Empty, Failed, MenuButton, Spinner, useAction, useAsk, useConfig, useMe, useTitle } from '../ui'

interface Team { id: number; name: string; folder_id: number; mine: boolean; owner: { id: number; name: string }; members: { user_id: number; name: string; username: string; role: string }[] }

export function TeamsPage() {
  useTitle('Teams')
  const ask = useAsk()
  const teams = useQuery({ queryKey: ['teams'], queryFn: () => get<{ teams: Team[] }>('/teams').then((r) => r.teams) })
  const create = () => ask({ title: 'New team', text: 'A team gets one shared folder. Everyone you add sees it right away.', confirm: 'Create team', input: { label: 'Team name' }, run: async (name) => { await post('/teams', { name }); refresh('teams'); refreshDrive() } })
  return (
    <>
      <div className="page-head"><div><h1>Teams</h1><p>One shared folder for a group of people, with a role for each.</p></div><button className="btn primary" onClick={create}><Users size={17} /> New team</button></div>
      {teams.isPending ? <Bones n={2} height={120} /> : teams.isError ? <Failed error={teams.error} /> : !teams.data.length ? (
        <Empty title="No teams yet" seed="8180c3c3e7e7ffff" actions={<button className="btn" onClick={create}>Create a team</button>}>Good for a family album or a project: add people once and they get everything you put in the folder.</Empty>
      ) : <div className="teams">{teams.data.map((t) => <TeamCard key={t.id} team={t} />)}</div>}
    </>
  )
}
function TeamCard({ team }: { team: Team }) {
  const ask = useAsk()
  const me = useMe().data!
  const [who, setWho] = useState('')
  const [role, setRole] = useState('editor')
  const { busy, error, run } = useAction()
  const save = (who: string, role: string) => call('PUT', `/teams/${team.id}/members`, { who, role }).then(() => refresh('teams'))
  return (
    <section className="team stack" aria-label={team.name}>
      <div className="row between wrap">
        <div><h2>{team.name}</h2><p className="small muted">{team.mine ? 'You own this team' : `Owned by ${team.owner.name}`}, {plural(team.members.length + 1, 'person').replace('persons', 'people')}</p></div>
        <div className="row"><Link className="btn" to={`/drive/${team.folder_id}`}><FolderOpen size={17} /> Open folder</Link>
          {team.mine ? <button className="icon-btn" aria-label={`Delete ${team.name}`} onClick={() => ask({ title: `Delete the team “${team.name}”?`, text: 'Members lose access. The folder and its files stay in your drive.', confirm: 'Delete team', danger: true, run: async () => { await del(`/teams/${team.id}`); refresh('teams'); refreshDrive() } })}><Trash2 size={17} /></button>
            : <button className="btn quiet" onClick={() => ask({ title: `Leave “${team.name}”?`, text: 'You lose access to the team folder.', confirm: 'Leave', danger: true, run: async () => { await del(`/teams/${team.id}/members/${me.id}`); refresh('teams'); refreshDrive() } })}><LogOut size={16} /> Leave</button>}
        </div>
      </div>
      <ul className="plainlist">{team.members.map((m) => (
        <li key={m.user_id} className="row"><Avatar name={m.name} id={m.user_id} /><div className="grow"><div className="clip">{m.name}</div><div className="small faint">@{m.username}</div></div>
          {team.mine ? <><select className="chip" aria-label={`Role of ${m.name}`} value={m.role} onChange={(e) => save(`@${m.username}`, e.target.value).catch(fail)}><Roles /></select><button className="icon-btn" aria-label={`Remove ${m.name}`} onClick={() => del(`/teams/${team.id}/members/${m.user_id}`).then(() => refresh('teams'), fail)}><Trash2 size={16} /></button></> : <span className="tag">{{ viewer: 'Can view', downloader: 'Can download', editor: 'Can edit' }[m.role]}</span>}
        </li>
      ))}</ul>
      {team.mine && (
        <form className="row wrap" onSubmit={(e) => { e.preventDefault(); run(() => save(who.trim(), role)).then((ok) => ok && setWho('')) }}>
          <input className="input" style={{ flex: '1 1 200px', width: 0 }} required placeholder="Email or @username" aria-label={`Add someone to ${team.name}`} value={who} onChange={(e) => setWho(e.target.value)} />
          <select className="input" aria-label="Role" value={role} onChange={(e) => setRole(e.target.value)}><Roles /></select>
          <button className="btn" disabled={busy}><UserPlus size={16} /> Add</button>
        </form>
      )}
      {error && <p className="form-error" role="alert">{error}</p>}
    </section>
  )
}
const Roles = () => <><option value="viewer">Can view</option><option value="downloader">Can download</option><option value="editor">Can edit</option></>

// --- administration -------------------------------------------------------------------------------

interface Overview {
  users: number; suspended: number; files: number; stored: number; logical: number; active_week: number; online: number; links: number; reports: number; uptime: number
  jobs: Record<string, number>; health: Record<string, { ok: boolean; ms?: number }>; failures: { id: number; kind: string; status: string; attempts: number; error: string | null; at: string }[]; integrations: Record<string, boolean>
}
interface Account { id: number; username: string; email: string; name: string; verified: boolean; admin: boolean; suspended: boolean; plan: string; quota: number; override: boolean; stored: number; mfa: boolean; created_at: string }
type Tab = 'System' | 'People' | 'Reports' | 'Audit'
export function AdminPage() {
  useTitle('Administration')
  const me = useMe().data!
  const [tab, setTab] = useState<Tab>('System')
  if (!me.is_admin) return <Empty title="This page is for administrators" />
  return (
    <>
      <div className="page-head"><h1>Administration</h1><div className="seg" role="tablist">{(['System', 'People', 'Reports', 'Audit'] as Tab[]).map((t) => <button key={t} role="tab" aria-selected={tab === t} onClick={() => setTab(t)}>{t}</button>)}</div></div>
      {tab === 'System' ? <System /> : tab === 'People' ? <People /> : tab === 'Reports' ? <Reports /> : <Audit />}
    </>
  )
}
const Ok = ({ ok }: { ok: boolean }) => (ok ? <CircleCheck size={17} className="good" aria-label="Working" /> : <CircleAlert size={17} className="bad" aria-label="Not working" />)
function System() {
  const data = useQuery({ queryKey: ['admin', 'overview'], queryFn: () => get<Overview>('/admin/overview'), refetchInterval: 15_000 })
  const check = useAction()
  const [result, setResult] = useState<Record<string, number> | null>(null)
  if (data.isPending) return <Bones n={4} height={70} />
  if (data.isError) return <Failed error={data.error} retry={() => data.refetch()} />
  const d = data.data
  const reconcile = (fix: boolean) => check.run(async () => setResult(await post('/admin/reconcile', { fix })))
  return (
    <>
      <dl className="figs num">
        <div><dt>People</dt><dd>{d.users}<small>{d.active_week} active this week, {d.online} online</small></dd></div>
        <div><dt>Files</dt><dd>{d.files.toLocaleString()}<small>{size(d.logical)}</small></dd></div>
        <div><dt>Stored</dt><dd>{size(d.stored)}<small>after sharing chunks</small></dd></div>
        <div><dt>Open links</dt><dd>{d.links}<small>{plural(d.reports, 'open report')}</small></dd></div>
      </dl>
      <div className="cols">
        <section><h2>Health</h2><ul className="plainlist">{Object.entries(d.health).map(([k, v]) => <li key={k} className="row"><Ok ok={v.ok} /><span className="grow">{k[0].toUpperCase() + k.slice(1)}</span><span className="small faint num">{v.ok ? `${v.ms} ms` : 'Failing'}</span></li>)}<li className="row between"><span>Running for</span><span className="small faint num">{d.uptime > 86400 ? plural(Math.floor(d.uptime / 86400), 'day') : plural(Math.floor(d.uptime / 3600), 'hour')}</span></li></ul></section>
        <section><h2>Optional parts</h2><ul className="plainlist">{Object.entries(d.integrations).map(([k, v]) => <li key={k} className="row between"><span>{k}</span><span className={`tag ${v ? 'good' : ''}`}>{v ? 'Set up' : 'Off'}</span></li>)}</ul></section>
        <section>
          <h2>Background jobs</h2>
          <p className="small muted num">{Object.entries(d.jobs).map(([k, v]) => `${v} ${k}`).join(', ') || 'The queue is empty'}</p>
          <ul className="plainlist">{d.failures.map((f) => <li key={f.id} className="row"><div className="grow"><div>{f.kind} <span className="small faint">{ago(f.at)}, {plural(f.attempts, 'try').replace('trys', 'tries')}</span></div><div className="small bad clip" title={f.error ?? ''}>{f.error}</div></div>{f.status === 'failed' && <button className="btn tiny" onClick={() => post(`/admin/jobs/${f.id}/retry`).then(() => refresh('admin'), fail)}>Retry</button>}</li>)}</ul>
        </section>
        <section className="stack" style={{ alignContent: 'start' }}>
          <h2>Storage check</h2>
          <p className="small muted">Compares the database with object storage. Repair removes leftovers and corrects counts; it never touches files in use.</p>
          <div className="row"><button className="btn" disabled={check.busy} onClick={() => reconcile(false)}>{check.busy && <Spinner size={15} />} Check</button><button className="btn" disabled={check.busy || !result} onClick={() => reconcile(true)}>Repair</button></div>
          {result && <dl className="facts num">{Object.entries(result).map(([k, v]) => <span key={k} style={{ display: 'contents' }}><dt>{k.replace('_', ' ')}</dt><dd>{String(v)}</dd></span>)}</dl>}
          {check.error && <p className="form-error">{check.error}</p>}
        </section>
      </div>
    </>
  )
}
function People() {
  const ask = useAsk()
  const me = useMe().data!
  const plans = useConfig().data?.plans ?? {}
  const [q, setQ] = useState('')
  const list = useInfiniteQuery({ queryKey: ['admin', 'users', q], initialPageParam: 0, queryFn: ({ pageParam }) => get<{ users: Account[]; next: number | null }>(`/admin/users?q=${encodeURIComponent(q)}&page=${pageParam}`), getNextPageParam: (l) => l.next, placeholderData: (old) => old })
  const save = (u: Account, change: object) => patch(`/admin/users/${u.id}`, change).then(() => { refresh('admin'); toast('Saved', 'good') }, fail)
  return (
    <>
      <input className="input" type="search" placeholder="Find by name or email" aria-label="Find people" value={q} onChange={(e) => setQ(e.target.value)} style={{ maxWidth: 360, marginBottom: 12 }} />
      {list.isPending ? <Bones /> : list.isError ? <Failed error={list.error} /> : (
        <div className="scroll"><table className="table num"><thead><tr><th>Person</th><th>Plan</th><th>Stored</th><th>Status</th><th>Joined</th><th><span className="sr">Actions</span></th></tr></thead>
          <tbody>{list.data.pages.flatMap((p) => p.users).map((u) => (
            <tr key={u.id}>
              <td><div>{u.name}</div><div className="small faint">{u.email}</div></td>
              <td>{plans[u.plan]?.name ?? u.plan}</td><td>{size(u.stored)} <span className="faint">of {size(u.quota)}</span></td>
              <td>{u.suspended ? <span className="tag bad">Suspended</span> : u.admin ? <span className="tag accent">Admin</span> : u.verified ? <span className="tag good">Active</span> : <span className="tag warn">Email not confirmed</span>}</td>
              <td className="small">{ago(u.created_at)}</td>
              <td><MenuButton className="btn tiny" label={`Change ${u.name}`} entries={() => [
                ...Object.entries(plans).map(([id, p]) => ({ label: `Plan: ${p.name}`, checked: u.plan === id, run: () => save(u, { plan: id }) })), 'line' as const,
                { label: 'Set storage limit…', run: () => ask({ title: `Storage limit for ${u.name}`, confirm: 'Save', input: { label: 'Gigabytes', type: 'number', value: String(Math.round((u.quota / 1024 ** 3) * 10) / 10) }, run: (v) => save(u, { quota: Math.round(Number(v) * 1024 ** 3) }) }) },
                u.override && { label: 'Use the plan’s limit', run: () => save(u, { reset_quota: true }) },
                !u.verified && { label: 'Mark email as confirmed', run: () => save(u, { verified: true }) },
                u.id !== me.id && { label: u.suspended ? 'Lift suspension' : 'Suspend', danger: !u.suspended, run: () => save(u, { suspended: !u.suspended }) },
              ]}>Change</MenuButton></td>
            </tr>
          ))}</tbody></table></div>
      )}
      {list.hasNextPage && <button className="btn" style={{ marginTop: 14 }} onClick={() => list.fetchNextPage()}>Show more</button>}
    </>
  )
}
interface Report { id: number; owner: string; reason: string; details: string; status: string; link_off: boolean; at: string }
function Reports() {
  const data = useQuery({ queryKey: ['admin', 'reports'], queryFn: () => get<{ reports: Report[] }>('/admin/reports').then((r) => r.reports) })
  const close = (r: Report, disable_link: boolean) => post(`/admin/reports/${r.id}`, { disable_link }).then(() => refresh('admin'), fail)
  if (data.isPending) return <Bones />
  if (!data.data?.length) return <Empty title="No reports">When a visitor reports a public link, it shows up here.</Empty>
  return <ul className="plainlist">{data.data.map((r) => <li key={r.id} className="row wrap"><div className="grow"><div>{{ malware: 'Harmful software', illegal: 'Illegal content', privacy: 'Private information' }[r.reason] ?? 'Something else'} <span className="small faint">in a link by {r.owner}, {ago(r.at)}</span></div>{r.details && <div className="small muted" style={{ overflowWrap: 'anywhere' }}>{r.details}</div>}</div>{r.status === 'open' ? <>{!r.link_off && <button className="btn tiny danger" onClick={() => close(r, true)}>Turn off link</button>}<button className="btn tiny" onClick={() => close(r, false)}>Close</button></> : <span className="tag">{r.link_off ? 'Link off' : 'Closed'}</span>}</li>)}</ul>
}
function Audit() {
  const list = useInfiniteQuery({ queryKey: ['admin', 'audit'], initialPageParam: 0, queryFn: ({ pageParam }) => get<{ events: { id: number; action: string; account: string | null; actor: string | null; ip: string; meta: object; at: string }[]; next: number | null }>(`/admin/audit${pageParam ? `?before=${pageParam}` : ''}`), getNextPageParam: (l) => l.next })
  if (list.isPending) return <Bones />
  if (list.isError) return <Failed error={list.error} />
  return (
    <>
      <p className="small muted" style={{ marginBottom: 10 }}>Sign-ins and administration only. What people do with their files stays private to them.</p>
      <div className="scroll"><table className="table num"><thead><tr><th>When</th><th>Event</th><th>Account</th><th>By</th><th>Address</th></tr></thead><tbody>{list.data.pages.flatMap((p) => p.events).map((e) => <tr key={e.id}><td className="small">{time(e.at)}</td><td>{e.action}{Object.keys(e.meta).length > 0 && <span className="small faint"> {Object.entries(e.meta).map(([k, v]) => `${k}: ${v}`).join(', ')}</span>}</td><td>{e.account}</td><td>{e.actor}</td><td className="small">{e.ip}</td></tr>)}</tbody></table></div>
      {list.hasNextPage && <button className="btn" style={{ marginTop: 14 }} onClick={() => list.fetchNextPage()}>Show older</button>}
    </>
  )
}
