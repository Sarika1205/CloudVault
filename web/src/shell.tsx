/** Frame around the signed-in app: navigation, command palette, uploads and global drop handling. */
import { useQuery } from '@tanstack/react-query'
import {
  Activity, ChartNoAxesColumn, CircleCheck, CircleX, Clock, CloudUpload, Copy, FileUp, Folder, FolderPlus, FolderUp, HardDrive, House, LogOut, Menu as MenuIcon, MessageCircleQuestion,
  Moon, Pause, Play, Plus, ScanSearch, Search, Send, Settings, ShieldCheck, Star, Sun, SunMoon, Trash2, Users, UsersRound, X, ChevronDown, ChevronUp, CornerDownLeft, type LucideIcon,
} from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { NavLink, Outlet, useLocation, useMatch, useNavigate } from 'react-router-dom'
import { get, plural, post, queries, size, type DupGroup, type Insights, type Item, type Listing, type Me } from './api'
import { chooseFiles, chooseFolder, MoveDialog, moveItems, useActions } from './actions'
import { ShareDialog } from './pages/share'
import { Viewer } from './pages/viewer'
import { cancelUpload, clearUploads, connect, disconnect, fail, live, pauseUpload, resumeUpload, setTheme, store, theme, toast, uploads, useStore } from './stores'
import { AskProvider, Avatar, Brand, KIND_ICON, MenuButton, Meter, Spinner, useConfig, useMe, type MenuEntry } from './ui'

export const palette = store(false)

const NAV: { to: string; label: string; icon: LucideIcon; words?: string }[][] = [
  [
    { to: '/', label: 'Overview', icon: House, words: 'home dashboard' },
    { to: '/drive', label: 'My Drive', icon: HardDrive, words: 'files folders' },
    { to: '/recent', label: 'Recent', icon: Clock },
    { to: '/starred', label: 'Starred', icon: Star, words: 'favourites favorites' },
  ],
  [
    { to: '/shared', label: 'Shared with me', icon: Users },
    { to: '/shared-by-me', label: 'Shared by me', icon: Send, words: 'links' },
    { to: '/teams', label: 'Teams', icon: UsersRound, words: 'workspaces' },
  ],
  [
    { to: '/duplicates', label: 'Duplicates', icon: Copy, words: 'same photos cleanup' },
    { to: '/assistant', label: 'Assistant', icon: MessageCircleQuestion, words: 'ask ai question' },
    { to: '/insights', label: 'Insights', icon: ChartNoAxesColumn, words: 'storage usage analytics' },
    { to: '/activity', label: 'Activity', icon: Activity, words: 'history log' },
    { to: '/trash', label: 'Trash', icon: Trash2, words: 'deleted bin' },
  ],
]
const THEMES = { system: SunMoon, light: Sun, dark: Moon }

async function signOut() {
  await post('/auth/logout').catch(() => {})
  disconnect()
  queries.clear()
  location.assign('/')
}
function accountMenu(me: Me, go: (to: string) => void): MenuEntry[] {
  return [
    { label: 'Settings', icon: Settings, run: () => go('/settings/profile') },
    { label: 'Security', icon: ShieldCheck, run: () => go('/settings/security') },
    me.is_admin && { label: 'Administration', icon: ScanSearch, run: () => go('/admin') },
    'line',
    ...(['system', 'light', 'dark'] as const).map((t) => ({ label: { system: 'Match device', light: 'Light', dark: 'Dark' }[t], icon: THEMES[t], checked: theme.get() === t, run: () => setTheme(t) })),
    'line',
    { label: 'Sign out', icon: LogOut, run: signOut },
  ]
}

export function Shell() {
  const me = useMe().data!
  const config = useConfig().data
  const online = useStore(live)
  const open = useStore(palette)
  const go = useNavigate()
  const actions = useActions()
  const folder = Number(useMatch('/drive/:folder')?.params.folder) || null
  const { pathname } = useLocation()
  const duplicates = useQuery({ queryKey: ['duplicates'], queryFn: () => get<{ groups: DupGroup[]; reclaimable: number }>('/duplicates') })
  const insights = useQuery({ queryKey: ['insights'], queryFn: () => get<Insights>('/insights') })
  const [over, setOver] = useState(false)

  useEffect(() => {
    connect()
    const key = (e: KeyboardEvent) => {
      const typing = (e.target as HTMLElement).closest?.('input, textarea, select, [contenteditable]')
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        palette.set((v) => !v)
      } else if (e.key === '/' && !typing && !document.querySelector('dialog[open]')) {
        e.preventDefault()
        palette.set(true)
      }
    }
    // A file dropped beside the drop area must not make the browser leave the app.
    const stop = (e: DragEvent) => e.dataTransfer?.types.includes('Files') && e.preventDefault()
    addEventListener('keydown', key)
    addEventListener('dragover', stop)
    addEventListener('drop', stop)
    return () => {
      disconnect()
      removeEventListener('keydown', key)
      removeEventListener('dragover', stop)
      removeEventListener('drop', stop)
    }
  }, [])
  useEffect(() => {
    // Newer browsers return a Promise from scrollTo; an effect may only return a clean-up function.
    scrollTo(0, 0)
  }, [pathname])

  const addMenu = (): MenuEntry[] => [
    { label: 'Upload files', icon: FileUp, run: () => chooseFiles(folder) },
    { label: 'Upload a folder', icon: FolderUp, run: () => chooseFolder(folder) },
    'line',
    { label: 'New folder', icon: FolderPlus, run: () => actions.newFolder(folder) },
  ]
  const used = insights.data
  return (
    <div className="shell">
      <a className="skip" href="#content">Skip to content</a>
      <aside className="side">
        <NavLink to="/" className="brand"><Brand name={config?.brand} /></NavLink>
        {NAV.map((group, i) => (
          <nav key={i} aria-label={['Files', 'Shared', 'Tools'][i]}>
            {i > 0 && <p className="group">{['', 'Together', 'Understand'][i]}</p>}
            {group.map(({ to, label, icon: Icon }) => (
              <NavLink
                key={to} to={to} end={to === '/'} className={`nav ${to === '/drive' && over ? 'drop' : ''}`}
                onDragOver={to === '/drive' ? (e) => { if (e.dataTransfer.types.includes('application/x-cv')) { e.preventDefault(); setOver(true) } } : undefined}
                onDragLeave={() => setOver(false)}
                onDrop={to === '/drive' ? (e) => { setOver(false); const d = e.dataTransfer.getData('application/x-cv'); if (d) moveItems(JSON.parse(d), null).catch(fail) } : undefined}
              >
                <Icon size={18} strokeWidth={1.9} /> {label}
                {to === '/duplicates' && !!duplicates.data?.groups.length && <span className="count num" aria-label={`${duplicates.data.groups.length} groups to review`}>{duplicates.data.groups.length}</span>}
              </NavLink>
            ))}
          </nav>
        ))}
        {used && (
          <NavLink to="/insights" className="quota">
            <Meter value={used.logical} max={used.quota} />
            <span className="num">{size(used.logical)} of {size(used.quota)} used</span>
          </NavLink>
        )}
      </aside>
      <div className="main">
        <div className="sheet">
          <header className="top">
            <button className="ask" onClick={() => palette.set(true)}>
              <Search size={17} /> <span className="clip">Search, jump or ask about your files</span>
              <span className="kbd">{/Mac|iP/.test(navigator.platform) ? '⌘' : 'Ctrl'} K</span>
            </button>
            <span className="grow" />
            <span className={`live ${online ? 'on' : ''}`} title={online ? 'Changes on your other devices appear here right away' : 'Reconnecting to live updates'}>
              <i /> <span>{online ? 'Live' : 'Reconnecting'}</span>
            </span>
            <span className="hide-s"><MenuButton label="Add files or folders" className="btn primary" entries={addMenu}><Plus size={17} /> Add</MenuButton></span>
            <MenuButton label="Account menu" entries={() => accountMenu(me, go)}><Avatar name={me.name} id={me.id} /></MenuButton>
          </header>
          <main className="content" id="content" tabIndex={-1}>
            {!me.email_verified && config?.mail && <VerifyNotice required={config.require_verification} />}
            <Outlet />
          </main>
        </div>
      </div>
      <nav className="tabbar" aria-label="Main">
        <NavLink to="/" end><House size={21} />Home</NavLink>
        <NavLink to="/drive"><HardDrive size={21} />Drive</NavLink>
        <span className="add" style={{ display: 'grid', justifyItems: 'center' }}><MenuButton label="Add files or folders" className="" entries={addMenu}><span><Plus size={22} /></span></MenuButton></span>
        <NavLink to="/duplicates"><Copy size={21} />Duplicates</NavLink>
        <MenuButton label="More pages" className="" entries={() => [...NAV.flat().filter((n) => !['/', '/drive', '/duplicates'].includes(n.to)).map((n) => ({ label: n.label, icon: n.icon, run: () => go(n.to) })), { label: 'Settings', icon: Settings, run: () => go('/settings/profile') }]}>
          <MenuIcon size={21} />More
        </MenuButton>
      </nav>
      <Dock />
      <MoveDialog />
      <ShareDialog />
      <Viewer />
      {open && <Palette folder={folder} close={() => palette.set(false)} />}
    </div>
  )
}
export const Frame = ({ children }: { children?: ReactNode }) => <AskProvider>{children ?? <Shell />}</AskProvider>

function VerifyNotice({ required }: { required: boolean }) {
  return (
    <div className="notice warn" style={{ marginBottom: 18 }}>
      <span className="grow">Confirm your email address {required ? 'to start uploading and sharing' : 'so you can reset your password if you forget it'}.</span>
      <button className="btn tiny" onClick={() => post('/auth/verify/resend').then(() => toast('Sent. Check your inbox.', 'good'), fail)}>Send the email again</button>
    </div>
  )
}

// --- uploads --------------------------------------------------------------------------------------

export function Dock() {
  const list = useStore(uploads)
  const [small, setSmall] = useState(false)
  if (!list.length) return null
  const busy = list.filter((u) => ['waiting', 'sending', 'sealing'].includes(u.state))
  const total = list.reduce((s, u) => s + u.size, 0)
  const sent = list.reduce((s, u) => s + u.sent, 0)
  const failed = list.filter((u) => u.state === 'failed').length
  return (
    <section className="dock" aria-label="Uploads">
      <header>
        <b className="grow num">
          {busy.length ? `Uploading ${plural(busy.length, 'file')}, ${total ? Math.floor((sent / total) * 100) : 100}%` : failed ? `${plural(failed, 'upload')} failed` : 'Uploads finished'}
        </b>
        <button className="icon-btn" aria-label={small ? 'Show uploads' : 'Hide uploads'} aria-expanded={!small} onClick={() => setSmall(!small)}>{small ? <ChevronUp size={18} /> : <ChevronDown size={18} />}</button>
        {!busy.length && <button className="icon-btn" aria-label="Clear finished uploads" onClick={clearUploads}><X size={18} /></button>}
      </header>
      {!small && (
        <ul>
          {list.map((u) => (
            <li key={u.key}>
              <div className="row">
                <span className="clip grow">{u.name}</span>
                {u.state === 'done' && <CircleCheck className="good" size={18} aria-label="Done" />}
                {u.state === 'failed' && <CircleX className="bad" size={18} aria-label="Failed" />}
                {u.state === 'sealing' && <Spinner size={16} />}
                {u.state === 'sending' && <button className="icon-btn" aria-label={`Pause ${u.name}`} onClick={() => pauseUpload(u.key)}><Pause size={15} /></button>}
                {(u.state === 'paused' || u.state === 'failed') && <button className="icon-btn" aria-label={`Resume ${u.name}`} onClick={() => resumeUpload(u.key)}><Play size={15} /></button>}
                {!['done', 'sealing'].includes(u.state) && <button className="icon-btn" aria-label={`Cancel ${u.name}`} onClick={() => cancelUpload(u.key)}><X size={15} /></button>}
              </div>
              {['sending', 'paused', 'waiting'].includes(u.state) && <Meter value={u.sent} max={u.size || 1} />}
              <span className={`small num ${u.state === 'failed' ? 'bad' : 'faint'}`}>
                {u.state === 'failed' ? u.error : u.state === 'sealing' ? 'Encrypting and checking for copies' : u.state === 'waiting' ? `Waiting, ${size(u.size)}` : u.state === 'done' ? size(u.size) : `${u.state === 'paused' ? 'Paused at ' : ''}${size(u.sent)} of ${size(u.size)}`}
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

// --- command palette ------------------------------------------------------------------------------

interface Command { key: string; label: string; detail?: string; icon: LucideIcon; run: () => void }
function Palette({ folder, close }: { folder: number | null; close: () => void }) {
  const [text, setText] = useState('')
  const [term, setTerm] = useState('')
  const [at, setAt] = useState(0)
  const ref = useRef<HTMLDialogElement>(null)
  const go = useNavigate()
  const actions = useActions()
  useEffect(() => {
    ref.current!.showModal()
  }, [])
  useEffect(() => {
    const t = setTimeout(() => setTerm(text.trim()), 160)
    return () => clearTimeout(t)
  }, [text])
  const found = useQuery({ queryKey: ['items', 'palette', term], queryFn: () => get<Listing>(`/items?view=search&q=${encodeURIComponent(term)}`), enabled: term.length > 0, placeholderData: (old) => old })
  const items: Item[] = term ? [...(found.data?.folders ?? []).slice(0, 4), ...(found.data?.files ?? []).slice(0, 7)] : []
  const match = (words: string) => text.toLowerCase().split(/\s+/).every((w) => words.toLowerCase().includes(w))
  const pages = NAV.flat().concat({ to: '/settings/profile', label: 'Settings', icon: Settings, words: 'profile account password plan theme' })
  const does: Command[] = [
    { key: 'upload', label: 'Upload files', icon: CloudUpload, run: () => chooseFiles(folder) },
    { key: 'upfolder', label: 'Upload a folder', icon: FolderUp, run: () => chooseFolder(folder) },
    { key: 'newfolder', label: 'New folder', icon: FolderPlus, run: () => actions.newFolder(folder) },
    { key: 'scan', label: 'Scan for duplicates', icon: ScanSearch, run: () => { post('/duplicates/scan').catch(fail); go('/duplicates') } },
    { key: 'theme', label: document.documentElement.dataset.theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme', icon: SunMoon, run: () => setTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark') },
  ]
  const groups: { title: string; list: Command[] }[] = [
    { title: 'Files', list: items.map((i) => ({ key: i.type + i.id, label: i.name, detail: i.type === 'file' ? size(i.size) : 'Folder', icon: i.type === 'file' ? KIND_ICON[i.kind] : Folder, run: () => actions.open(i, items) })) },
    { title: 'Ask and search', list: text.trim() ? [
      { key: 'all', label: `See all files matching “${text.trim()}”`, icon: Search, run: () => go(`/search?q=${encodeURIComponent(text.trim())}`) },
      { key: 'ask', label: `Ask the assistant: ${text.trim()}`, icon: MessageCircleQuestion, run: () => go('/assistant', { state: { ask: text.trim() } }) },
    ] : [] },
    { title: 'Do', list: does.filter((c) => match(c.label)) },
    { title: 'Go to', list: pages.filter((p) => match(`${p.label} ${p.words ?? ''}`)).map((p) => ({ key: p.to, label: p.label, icon: p.icon, run: () => go(p.to) })) },
  ].filter((g) => g.list.length)
  const flat = groups.flatMap((g) => g.list)
  const cursor = Math.min(at, flat.length - 1)
  const pick = (c?: Command) => {
    if (!c) return
    close()
    c.run()
  }
  const key = (e: React.KeyboardEvent) => {
    if (e.nativeEvent.isComposing) return
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      const next = (cursor + (e.key === 'ArrowDown' ? 1 : -1) + flat.length) % flat.length
      setAt(next)
      document.getElementById(`cmd-${next}`)?.scrollIntoView({ block: 'nearest' })
    } else if (e.key === 'Enter') {
      e.preventDefault()
      pick(flat[cursor])
    }
  }
  return (
    <dialog ref={ref} className="palette" aria-label="Search and commands" onClose={close} onMouseDown={(e) => e.target === e.currentTarget && close()}>
      <div className="find">
        {found.isFetching ? <Spinner /> : <Search size={18} />}
        <input
          autoFocus value={text} onChange={(e) => { setText(e.target.value); setAt(0) }} onKeyDown={key} placeholder="Search, jump or ask about your files"
          role="combobox" aria-expanded aria-controls="cmd-list" aria-activedescendant={`cmd-${cursor}`} aria-label="Search, jump or ask about your files"
        />
        <button className="icon-btn" aria-label="Close" onClick={close}><X size={17} /></button>
      </div>
      <ul id="cmd-list" role="listbox" aria-label="Results">
        {groups.map((g) => [
          <li key={g.title} className="sep" role="presentation">{g.title}</li>,
          ...g.list.map((c) => {
            const i = flat.indexOf(c)
            return (
              <li key={c.key} id={`cmd-${i}`} role="option" aria-selected={i === cursor} onMouseMove={() => setAt(i)} onClick={() => pick(c)}>
                <c.icon size={18} className="faint" /> <span className="clip grow">{c.label}</span>
                {c.detail && <span className="small faint num">{c.detail}</span>}
                {i === cursor && <CornerDownLeft size={15} className="faint" aria-hidden />}
              </li>
            )
          }),
        ])}
      </ul>
    </dialog>
  )
}
