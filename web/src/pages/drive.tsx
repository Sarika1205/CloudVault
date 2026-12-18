/** Every list of files: the drive itself, recent, starred, shared, trash and search. */
import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { ArrowDown, ArrowUp, ChevronRight, CloudUpload, Download, EllipsisVertical, Folder, FolderInput, FolderPlus, LayoutGrid, List, RotateCcw, Share2, Star, Trash2, X, CircleOff } from 'lucide-react'
import { useEffect, useRef, useState, type DragEvent, type KeyboardEvent, type MouseEvent } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { ago, clock, get, KIND_LABEL, plural, post, refreshDrive, size, type FileItem, type FolderItem, type Item, type Kind, type Listing } from '../api'
import { can, chooseFiles, dropFiles, ids, moveItems, overlay, useActions } from '../actions'
import { fail, toast } from '../stores'
import { Avatar, Bones, Empty, Failed, Mark, Menu, MenuButton, Thumb, useAsk, useConfig, useTitle, type MenuEntry } from '../ui'

export type View = 'drive' | 'recent' | 'starred' | 'shared' | 'by-me' | 'trash' | 'search'
const TITLES: Record<View, string> = { drive: 'My Drive', recent: 'Recent', starred: 'Starred', shared: 'Shared with me', 'by-me': 'Shared by me', trash: 'Trash', search: 'Search' }
const DRAG = 'application/x-cv'
const keyOf = (i: Item) => `${i.type}${i.id}`
type Sort = 'name' | 'size' | 'modified' | 'created'

export function DrivePage({ view }: { view: View }) {
  const { folder: param } = useParams()
  const [search, setSearch] = useSearchParams()
  const folder = param ? Number(param) : null
  // A new folder or view starts with a fresh selection, filter and scroll position.
  return <Files key={`${view}${folder}${search.get('q')}`} view={view} folder={folder} q={search.get('q') ?? ''} setQ={(q) => setSearch({ q }, { replace: true })} />
}

function Files({ view, folder, q, setQ }: { view: View; folder: number | null; q: string; setQ: (q: string) => void }) {
  const actions = useActions()
  const ask = useAsk()
  const config = useConfig().data
  const [grid, setGrid] = useState(localStorage.getItem('cv-view') !== 'list')
  const [sort, setSort] = useState<{ by: Sort; dir: 'asc' | 'desc' }>(view === 'recent' || view === 'search' ? { by: 'modified', dir: 'desc' } : { by: 'name', dir: 'asc' })
  const [kinds, setKinds] = useState<Kind[]>([])
  const [days, setDays] = useState(0)
  const [chosen, setChosen] = useState<Set<string>>(new Set())
  const [cursor, setCursor] = useState(-1)
  const [anchor, setAnchor] = useState(0)
  const [over, setOver] = useState<string | null>(null)
  const [context, setContext] = useState<{ x: number; y: number; entries: MenuEntry[] } | null>(null)
  const area = useRef<HTMLDivElement>(null)

  const params = new URLSearchParams({ view, sort: sort.by, dir: sort.dir })
  if (view === 'trash' && sort.by === 'name') params.delete('sort'), params.set('dir', 'desc')
  if (folder) params.set('folder', String(folder))
  if (q) params.set('q', q)
  if (kinds.length) params.set('kind', kinds.join())
  if (days) params.set('days', String(days))
  const list = useInfiniteQuery({
    queryKey: ['items', params.toString()],
    queryFn: ({ pageParam }) => get<Listing>(`/items?${params}&page=${pageParam}`),
    initialPageParam: 0,
    getNextPageParam: (last) => last.next,
    placeholderData: (old) => old,
  })
  const first = list.data?.pages[0]
  const folders = first?.folders ?? []
  const files = list.data?.pages.flatMap((p) => p.files) ?? []
  const items: Item[] = [...folders, ...files]
  const picked = items.filter((i) => chosen.has(keyOf(i)))
  const crumbs = first?.crumbs ?? []
  const title = view === 'drive' ? crumbs.at(-1)?.name ?? (folder ? 'Folder' : 'My Drive') : view === 'search' && q ? `Results for “${q}”` : TITLES[view]
  useTitle(title)
  const writable = view === 'drive' && !!first && can(first.role, 'editor')
  const filtering = kinds.length > 0 || days > 0

  useEffect(() => {
    document.getElementById(`item-${cursor}`)?.scrollIntoView({ block: 'nearest' })
  }, [cursor])

  // --- selection ---
  const select = (i: number, e: { shiftKey: boolean; ctrlKey: boolean; metaKey: boolean }, toggle = false) => {
    const key = keyOf(items[i])
    if (e.shiftKey) {
      const [a, b] = [Math.min(anchor, i), Math.max(anchor, i)]
      setChosen(new Set(items.slice(a, b + 1).map(keyOf)))
    } else if (toggle || e.ctrlKey || e.metaKey) {
      const next = new Set(chosen)
      next.has(key) ? next.delete(key) : next.add(key)
      setChosen(next)
      setAnchor(i)
    } else {
      setChosen(new Set([key]))
      setAnchor(i)
    }
    setCursor(i)
  }
  const open = (i: Item) => (i.trashed_at ? toast('Restore this first to open it.') : actions.open(i, items))
  const keys = (e: KeyboardEvent) => {
    if ((e.target as HTMLElement).closest('input, button, select, [role=menu]') && !['Escape', 'Delete'].includes(e.key) && !e.key.startsWith('Arrow')) return
    const columns = grid ? Math.max(1, Math.round((area.current?.querySelector('.tiles')?.clientWidth ?? 200) / (area.current?.querySelector('.tile')?.clientWidth ?? 200))) : 1
    const steps: Record<string, number> = { ArrowDown: columns, ArrowUp: -columns, ...(grid ? { ArrowRight: 1, ArrowLeft: -1 } : {}) }
    const current = items[cursor]
    const targets = picked.length ? picked : current ? [current] : []
    if (e.key in steps && items.length) {
      e.preventDefault()
      const next = Math.max(0, Math.min(items.length - 1, cursor < 0 ? 0 : cursor + steps[e.key]))
      select(next, { shiftKey: e.shiftKey, ctrlKey: false, metaKey: false })
    } else if ((e.ctrlKey || e.metaKey) && e.key === 'a') {
      e.preventDefault()
      setChosen(new Set(items.map(keyOf)))
    } else if (e.key === 'Escape') setChosen(new Set())
    else if ((e.key === 'Enter' || e.key === ' ') && current) {
      e.preventDefault()
      open(current)
    } else if (e.key === 'Delete' && targets.length) {
      if (view === 'trash') actions.purge(targets)
      else if (targets.every((t) => can(t.role, 'editor'))) actions.trash(targets)
      setChosen(new Set())
    } else if (e.key === 'F2' && targets.length === 1 && can(targets[0].role, 'editor')) actions.rename(targets[0])
  }
  const menu = (e: MouseEvent, i: number) => {
    e.preventDefault()
    const item = items[i]
    const group = chosen.has(keyOf(item)) ? picked : [item]
    if (group.length === 1) select(i, { shiftKey: false, ctrlKey: false, metaKey: false })
    setContext({ x: e.clientX, y: e.clientY, entries: actions.menu(group, items) })
  }

  // --- drag and drop ---
  const drag = (e: DragEvent, item: Item) => {
    const group = chosen.has(keyOf(item)) ? picked : [item]
    if (view === 'trash' || !group.every((i) => can(i.role, 'editor'))) return e.preventDefault()
    e.dataTransfer.setData(DRAG, JSON.stringify(ids(group)))
    e.dataTransfer.effectAllowed = 'move'
  }
  /** Accept internal moves and, for real folders, files from the computer. */
  const target = (key: string, id: number | null) => ({
    onDragOver: (e: DragEvent) => {
      if (!writable || ![DRAG, 'Files'].some((t) => e.dataTransfer.types.includes(t))) return
      e.preventDefault()
      e.stopPropagation()
      setOver(key)
    },
    onDragLeave: (e: DragEvent) => !e.currentTarget.contains(e.relatedTarget as Node) && setOver(null),
    onDrop: (e: DragEvent) => {
      if (!writable) return
      e.preventDefault()
      e.stopPropagation()
      setOver(null)
      const data = e.dataTransfer.getData(DRAG)
      if (!data) return void dropFiles(e.dataTransfer, id).catch(fail)
      const moving = JSON.parse(data) as { files: number[]; folders: number[] }
      if (key === 'here' || (id && moving.folders.includes(id))) return
      moveItems(moving, id).then(() => { toast('Moved', 'good'); setChosen(new Set()) }, fail)
    },
  })
  const common = (item: Item, i: number) => ({
    id: `item-${i}`,
    onClick: (e: MouseEvent) => select(i, e),
    onDoubleClick: () => open(item),
    onContextMenu: (e: MouseEvent) => menu(e, i),
    draggable: view !== 'trash',
    onDragStart: (e: DragEvent) => drag(e, item),
    'data-on': chosen.has(keyOf(item)),
  })
  const classes = (base: string, item: Item, i: number) => `${base} ${chosen.has(keyOf(item)) ? 'on' : ''} ${cursor === i && chosen.size !== 1 ? 'cursor' : ''} ${over === keyOf(item) ? 'drop' : ''}`
  const box = (item: Item, i: number) => (
    <input type="checkbox" className="check" aria-label={`Select ${item.name}`} checked={chosen.has(keyOf(item))} onChange={() => {}} onClick={(e) => { e.stopPropagation(); select(i, e, true) }} onDoubleClick={(e) => e.stopPropagation()} />
  )
  const more = (item: Item) => <MenuButton label={`Actions for ${item.name}`} entries={() => actions.menu([item], items)}><EllipsisVertical size={17} /></MenuButton>
  const name = (item: Item) => (
    <button className="name-btn clip" title={item.name} onClick={(e) => { if (!e.ctrlKey && !e.metaKey && !e.shiftKey) { e.stopPropagation(); open(item) } }}>{item.name}</button>
  )

  return (
    <>
      <div className="page-head">
        <div style={{ minWidth: 0 }}>
          {view === 'drive' ? (
            <nav className="crumbs" aria-label="Folder path">
              {folder && <Link to="/drive" className={over === 'root' ? 'drop' : ''} {...target('root', null)}>My Drive</Link>}
              {crumbs.slice(0, -1).map((c) => (
                <span key={c.id} className="row" style={{ gap: 2 }}><ChevronRight size={17} /><Link className={`clip ${over === `c${c.id}` ? 'drop' : ''}`} to={`/drive/${c.id}`} {...target(`c${c.id}`, c.id)}>{c.name}</Link></span>
              ))}
              {folder && <ChevronRight size={17} />}
              <h1 className="clip">{title}</h1>
            </nav>
          ) : <h1>{title}</h1>}
          {view === 'trash' && <p>Items are erased for good {plural(config?.trash_days ?? 30, 'day')} after you delete them. They count towards your storage until then.</p>}
          {view === 'by-me' && <p>Everything you have given someone access to, by name or by link.</p>}
        </div>
        <div className="row">
          {folder && <Presence folder={folder} />}
          {view === 'trash' && items.length > 0 && (
            <button className="btn danger" onClick={() => ask({
              title: 'Empty the trash?', text: 'Everything in it is erased. This cannot be undone.', confirm: 'Empty trash', danger: true,
              run: async () => { const r = await post<{ freed: number }>('/trash/empty'); refreshDrive(); toast(`Trash emptied. ${size(r.freed)} freed.`, 'good') },
            })}><Trash2 size={16} /> Empty trash</button>
          )}
          {writable && <button className="btn" onClick={() => actions.newFolder(folder)}><FolderPlus size={17} /> <span className="hide-s">New folder</span></button>}
          {writable && <button className="btn" onClick={() => chooseFiles(folder)}><CloudUpload size={17} /> <span className="hide-s">Upload</span></button>}
        </div>
      </div>
      {view === 'search' && <input className="input" type="search" defaultValue={q} placeholder="Search file names" aria-label="Search file names" style={{ marginBottom: 14 }} onKeyDown={(e) => e.key === 'Enter' && setQ(e.currentTarget.value.trim())} />}
      {view !== 'trash' && (
        <div className="tools">
          <div className="chips" role="group" aria-label="Filter by type">
            {(['image', 'video', 'document', 'audio', 'archive'] as Kind[]).map((k) => (
              <button key={k} className="chip" aria-pressed={kinds.includes(k)} onClick={() => setKinds(kinds.includes(k) ? kinds.filter((x) => x !== k) : [...kinds, k])}>{KIND_LABEL[k]}</button>
            ))}
            <select className="chip" aria-label="Filter by date" value={days} onChange={(e) => setDays(Number(e.target.value))}>
              <option value={0}>Any time</option><option value={1}>Today</option><option value={7}>Last 7 days</option><option value={30}>Last 30 days</option><option value={365}>Last year</option>
            </select>
            {filtering && <button className="btn quiet tiny" onClick={() => { setKinds([]); setDays(0) }}><X size={14} /> Clear</button>}
          </div>
          <span className="grow" />
          <select className="chip" aria-label="Sort by" value={`${sort.by} ${sort.dir}`} onChange={(e) => { const [by, dir] = e.target.value.split(' '); setSort({ by: by as Sort, dir: dir as 'asc' }) }}>
            <option value="name asc">Name, A to Z</option><option value="name desc">Name, Z to A</option><option value="modified desc">Newest change</option><option value="modified asc">Oldest change</option><option value="size desc">Largest</option><option value="size asc">Smallest</option><option value="created desc">Newest upload</option>
          </select>
          <div className="seg" role="group" aria-label="Layout">
            {([[true, LayoutGrid, 'Grid'], [false, List, 'List']] as const).map(([on, Icon, label]) => (
              <button key={label} aria-pressed={grid === on} aria-label={label} onClick={() => { setGrid(on); localStorage.setItem('cv-view', on ? 'grid' : 'list') }}><Icon size={16} /></button>
            ))}
          </div>
        </div>
      )}
      <div ref={area} className="drive" tabIndex={0} aria-label={`${title}, ${plural(items.length, 'item')}`} role="region" onKeyDown={keys} onClick={(e) => e.target === e.currentTarget && setChosen(new Set())} {...target('here', folder)}>
        {over === 'here' && <div className="drop-veil">Drop to upload into {folder ? `“${title}”` : 'My Drive'}</div>}
        {list.isPending ? (grid ? <div className="tiles">{Array.from({ length: 10 }, (_, i) => <div key={i} className="bone" style={{ height: 176 }} />)}</div> : <Bones n={8} />)
          : list.isError && !items.length ? <Failed error={list.error} retry={() => list.refetch()} />
          : !items.length ? <Nothing view={view} filtering={filtering} folder={folder} writable={writable} q={q} />
          : grid ? (
            <>
              {!!folders.length && <div className="folders">{folders.map((f, i) => (
                <div key={f.id} className={classes('folder', f, i)} {...common(f, i)} {...target(keyOf(f), f.id)}>
                  <FolderGlyph folder={f} /> <div className="grow">{name(f)}<span className="small faint num">{plural(f.files, 'file')}</span></div>
                  {f.starred && <Star size={14} color="#f2b632" fill="#f2b632" aria-label="Starred" />}{more(f)}
                </div>
              ))}</div>}
              <div className="tiles">{files.map((f, n) => {
                const i = n + folders.length
                return (
                  <div key={f.id} className={classes('tile', f, i)} {...common(f, i)}>
                    <div className="pic"><Thumb file={f} size={34} named />{f.duration ? <span className="dur num">{clock(f.duration)}</span> : null}</div>
                    {box(f, i)}{f.starred && <Star className="star" size={17} aria-label="Starred" />}
                    <div className="cap"><div className="grow">{name(f)}<div className="small faint num">{size(f.size)}, {ago(f.modified_at)}</div></div>{more(f)}</div>
                  </div>
                )
              })}</div>
            </>
          ) : (
            <div className="lines">
              <div className="line head"><span /><span />
                {([['name', 'Name', ''], ['', 'Owner', 'c-owner'], ['modified', 'Changed', 'c-date'], ['size', 'Size', 'c-size']] as const).map(([by, label, cls]) => by ? (
                  <button key={label} className={cls} onClick={() => setSort({ by, dir: sort.by === by && sort.dir === 'asc' ? 'desc' : 'asc' })}>{label} {sort.by === by && (sort.dir === 'asc' ? <ArrowUp size={13} /> : <ArrowDown size={13} />)}</button>
                ) : <span key={label} className={cls}>{label}</span>)}
                <span className="c-mark" title="Files with the same bytes have the same mark">Mark</span><span />
              </div>
              {items.map((f, i) => (
                <div key={keyOf(f)} className={classes('line', f, i)} {...common(f, i)} {...(f.type === 'folder' ? target(keyOf(f), f.id) : {})}>
                  {box(f, i)}
                  <div className="mini">{f.type === 'file' ? <Thumb file={f} /> : <FolderGlyph folder={f} />}</div>
                  <div className="row">{name(f)}{f.starred && <Star size={14} color="#f2b632" fill="#f2b632" aria-label="Starred" />}{f.shared && <Share2 size={14} className="faint" aria-label="Shared" />}</div>
                  <span className="small muted clip c-owner">{f.owner.me ? 'You' : f.owner.name}</span>
                  <span className="small muted c-date">{ago(f.trashed_at ?? f.modified_at)}</span>
                  <span className="small muted num c-size">{f.type === 'file' ? size(f.size) : plural(f.files, 'file')}</span>
                  <span className="c-mark">{f.type === 'file' && <Mark value={f.mark} size={26} label="Content mark" />}</span>
                  {more(f)}
                </div>
              ))}
            </div>
          )}
        {list.hasNextPage && <div className="row" style={{ justifyContent: 'center', marginTop: 20 }}><button className="btn" disabled={list.isFetchingNextPage} onClick={() => list.fetchNextPage()}>Show more</button></div>}
      </div>
      {picked.length > 0 && (
        <div className="selection" role="toolbar" aria-label="Selected items">
          <span className="num" style={{ whiteSpace: 'nowrap', paddingRight: 8 }}>{picked.length} selected</span>
          {view === 'trash' ? (
            <><Act icon={RotateCcw} label="Restore" run={() => actions.restore(picked)} /><Act icon={Trash2} label="Delete forever" run={() => actions.purge(picked)} /></>
          ) : (
            <>
              {picked.every((i) => can(i.role, 'downloader')) && <Act icon={Download} label="Download" run={() => actions.download(picked)} />}
              {picked.length === 1 && can(picked[0].role, 'owner') && <Act icon={Share2} label="Share" run={() => overlay.set({ kind: 'share', item: picked[0] })} />}
              <Act icon={Star} label="Star" run={() => actions.star(picked)} />
              {picked.every((i) => can(i.role, 'editor')) && <Act icon={FolderInput} label="Move" run={() => overlay.set({ kind: 'move', items: picked, copy: false })} />}
              {picked.every((i) => can(i.role, 'editor')) && <Act icon={Trash2} label="Trash" run={() => actions.trash(picked).then(() => setChosen(new Set()))} />}
            </>
          )}
          <button className="btn" aria-label="Clear selection" onClick={() => setChosen(new Set())}><X size={17} /></button>
        </div>
      )}
      {context && <Menu at={context} entries={context.entries} onClose={() => setContext(null)} />}
    </>
  )
}
const Act = ({ icon: Icon, label, run }: { icon: typeof X; label: string; run: () => void }) => (
  <button className="btn" onClick={run} aria-label={label} title={label}><Icon size={17} /> <span className="hide-s">{label}</span></button>
)
const FolderGlyph = ({ folder }: { folder: FolderItem }) => (folder.scan_excluded ? <CircleOff size={19} aria-label="Folder, not scanned for duplicates" /> : <Folder size={21} fill="currentColor" fillOpacity={0.16} aria-label="Folder" />)

function Nothing({ view, filtering, folder, writable, q }: { view: View; filtering: boolean; folder: number | null; writable: boolean; q: string }) {
  if (filtering) return <Empty title="Nothing matches these filters">Clear a filter to see more files.</Empty>
  const text: Record<View, [string, string]> = {
    drive: folder ? ['This folder is empty', 'Drop files here or use Upload.'] : ['Your drive is ready', 'Drop files or whole folders anywhere on this page. Each file gets a mark drawn from its contents, so copies are easy to spot.'],
    recent: ['Nothing recent yet', 'Files you upload or change show up here.'],
    starred: ['No starred items', 'Star the files and folders you return to often.'],
    shared: ['Nothing shared with you yet', 'When someone gives you access to a file or folder, it appears here right away.'],
    'by-me': ['You haven’t shared anything', 'Choose Share on a file or folder to add people or make a link.'],
    trash: ['The trash is empty', 'Deleted files wait here before they are erased.'],
    search: q ? ['No files found', 'Check the spelling or try fewer words. The assistant can also search inside documents.'] : ['Search your files', 'Type part of a file name above.'],
  }
  return (
    <Empty title={text[view][0]} actions={writable && <button className="btn primary" onClick={() => chooseFiles(folder)}><CloudUpload size={17} /> Upload files</button>}>{text[view][1]}</Empty>
  )
}

function Presence({ folder }: { folder: number }) {
  const { data } = useQuery({ queryKey: ['presence', folder], queryFn: () => post<{ people: { id: number; name: string }[] }>('/presence', { folder_id: folder }), refetchInterval: 20_000, staleTime: 0, retry: false })
  if (!data?.people.length) return null
  const names = data.people.map((p) => p.name).join(', ')
  return <span className="avatars" title={`Here now: ${names}`}><span className="sr">Here now: {names}</span>{data.people.slice(0, 5).map((p) => <Avatar key={p.id} {...p} />)}</span>
}

/** Plain strip of files used on overview and insights. */
export function FileStrip({ files }: { files: FileItem[] }) {
  const { open } = useActions()
  return (
    <div className="strip">
      {files.map((f) => (
        <button key={f.id} className="tile" onClick={() => open(f, files)}>
          <div className="pic"><Thumb file={f} size={32} named />{f.duration ? <span className="dur num">{clock(f.duration)}</span> : null}</div>
          <div className="cap"><div className="grow"><div className="clip">{f.name}</div><div className="small faint num">{size(f.size)}, {ago(f.modified_at)}</div></div></div>
        </button>
      ))}
    </div>
  )
}
