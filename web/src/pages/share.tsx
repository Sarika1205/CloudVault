/** Give people or a link access to a file or folder. */
import { useQuery } from '@tanstack/react-query'
import { Check, Copy, Link2, Lock, Trash2, UserPlus } from 'lucide-react'
import { useState, type FormEvent } from 'react'
import { day, del, get, patch, plural, post, queries, refresh, type Item } from '../api'
import { overlay } from '../actions'
import { fail, toast, useStore } from '../stores'
import { Avatar, Bones, copyText, Dialog, Failed, useAction } from '../ui'

interface Person { id: number; role: string; name: string; detail: string }
interface Link { id: number; url: string | null; permission: string; password: boolean; expires_at: string | null; visits: number; live: boolean; created_at: string }
const ROLES = [['viewer', 'Can view'], ['downloader', 'Can download'], ['editor', 'Can edit']] as const
const LINK_LABEL: Record<string, string> = { view: 'View only', download: 'View and download', edit: 'Edit and add files', drop: 'Collect files only' }

export function ShareDialog() {
  const state = useStore(overlay)
  return state?.kind === 'share' ? <ShareBox key={state.item.type + state.item.id} item={state.item} close={() => overlay.set(null)} /> : null
}
function ShareBox({ item, close }: { item: Item; close: () => void }) {
  const target = { [`${item.type}_id`]: item.id }
  const key = ['shares', item.type, item.id]
  const shares = useQuery({ queryKey: key, queryFn: () => get<{ people: Person[]; links: Link[] }>(`/shares?${item.type}_id=${item.id}`) })
  const [who, setWho] = useState('')
  const [role, setRole] = useState('viewer')
  const [link, setLink] = useState({ permission: 'view', password: '', days: '7' })
  const [copied, setCopied] = useState(0)
  const person = useAction()
  const maker = useAction()
  const reload = () => { queries.invalidateQueries({ queryKey: key }); refresh('items') }
  const invite = async (e: FormEvent) => {
    e.preventDefault()
    if (await person.run(() => post('/shares', { ...target, who: who.trim(), role }))) {
      toast(`Shared with ${who.trim()}`, 'good')
      setWho('')
      reload()
    }
  }
  const copy = (l: Link) =>
    copyText(l.url!).then(() => { setCopied(l.id); setTimeout(() => setCopied(0), 2000) }, () => toast('Copying is blocked in this browser. Select the link and copy it.', 'bad'))
  const create = async (e: FormEvent) => {
    e.preventDefault()
    await maker.run(async () => {
      await post('/links', { ...target, permission: link.permission, password: link.password || null, days: Number(link.days) || null })
      setLink({ ...link, password: '' })
      reload()
      toast('Link created', 'good')
    })
  }
  return (
    <Dialog title={`Share “${item.name}”`} onClose={close} wide>
      <form className="row wrap" onSubmit={invite}>
        <input className="input" style={{ flex: '1 1 220px', width: 0 }} value={who} onChange={(e) => setWho(e.target.value)} placeholder="Email or @username" aria-label="Email or username" required autoFocus />
        <select className="input" value={role} onChange={(e) => setRole(e.target.value)} aria-label="Access">{ROLES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>
        <button className="btn primary" disabled={person.busy}><UserPlus size={16} /> Invite</button>
      </form>
      {person.error && <p className="form-error" role="alert">{person.error}</p>}
      {shares.isPending ? <Bones n={2} height={40} /> : shares.isError ? <Failed error={shares.error} /> : (
        <>
          {!!shares.data.people.length && (
            <ul className="plainlist" aria-label="People with access">
              {shares.data.people.map((p) => (
                <li key={p.id} className="row">
                  <Avatar name={p.name} id={p.id} />
                  <div className="grow"><div className="clip">{p.name}</div><div className="small faint clip">{p.detail}</div></div>
                  <select className="chip" value={p.role} aria-label={`Access for ${p.name}`} onChange={(e) => patch(`/shares/${p.id}`, { role: e.target.value }).then(reload, fail)}>{ROLES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>
                  <button className="icon-btn" aria-label={`Remove ${p.name}`} onClick={() => del(`/shares/${p.id}`).then(reload, fail)}><Trash2 size={16} /></button>
                </li>
              ))}
            </ul>
          )}
          <div style={{ borderTop: '1px solid var(--line)', paddingTop: 16 }} className="stack">
            <div><h3>Link</h3><p className="small muted">Anyone who has the link can open it, without an account.</p></div>
            {shares.data.links.map((l) => (
              <div key={l.id} className="row wrap" style={{ background: 'var(--sunk)', borderRadius: 12, padding: '10px 12px' }}>
                {l.password ? <Lock size={16} aria-label="Password protected" /> : <Link2 size={16} />}
                <div className="grow" style={{ minWidth: 190 }}>
                  <div className="clip mono" title={l.url ?? ''}>{l.url ?? 'Link hidden'}</div>
                  <div className="small faint num">{LINK_LABEL[l.permission]}, {l.live ? (l.expires_at ? `until ${day(l.expires_at)}` : 'no end date') : <span className="bad">expired</span>}, {plural(l.visits, 'visit')}</div>
                </div>
                {l.url && <button className="btn tiny" onClick={() => copy(l)}>{copied === l.id ? <><Check size={15} /> Copied</> : <><Copy size={15} /> Copy</>}</button>}
                <button className="btn tiny danger" onClick={() => del(`/links/${l.id}`).then(() => { reload(); toast('Link turned off') }, fail)}>Turn off</button>
              </div>
            ))}
            <form className="row wrap" onSubmit={create} style={{ alignItems: 'end' }}>
              <label className="field"><span>Allows</span>
                <select className="input" value={link.permission} onChange={(e) => setLink({ ...link, permission: e.target.value })}>
                  {Object.entries(LINK_LABEL).filter(([v]) => item.type === 'folder' || v === 'view' || v === 'download').map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                </select>
              </label>
              <label className="field"><span>Ends after</span>
                <select className="input" value={link.days} onChange={(e) => setLink({ ...link, days: e.target.value })}><option value="1">1 day</option><option value="7">7 days</option><option value="30">30 days</option><option value="365">1 year</option><option value="0">Never</option></select>
              </label>
              <label className="field" style={{ flex: '1 1 150px' }}><span>Password (optional)</span><input className="input" type="password" autoComplete="new-password" value={link.password} onChange={(e) => setLink({ ...link, password: e.target.value })} /></label>
              <button className="btn" disabled={maker.busy}><Link2 size={16} /> Create link</button>
            </form>
            {link.permission === 'drop' && <p className="small muted">Visitors can add files to this folder but can’t see what is inside.</p>}
            {maker.error && <p className="form-error" role="alert">{maker.error}</p>}
          </div>
        </>
      )}
    </Dialog>
  )
}
