/** Everything a person can do to files and folders, shared by every list, menu and the command palette. */
import { useQuery } from '@tanstack/react-query'
import {
  CircleOff, Copy, Download, Eye, FolderInput, FolderOpen, Folder, History, Pencil, RotateCcw, ScanSearch, Share2, Star, StarOff, Trash2, House,
} from 'lucide-react'
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { call, get, patch, plural, post, refreshDrive, size, type Item, type Role } from './api'
import { addUploads, fail, store, toast, useStore } from './stores'
import { Dialog, useAction, useAsk, Bones, type MenuEntry } from './ui'

type Overlay = { kind: 'share'; item: Item } | { kind: 'move'; items: Item[]; copy: boolean } | null
export const overlay = store<Overlay>(null)
/** The files around the open one, so the viewer can step through them. */
export const around = store<number[]>([])

export const ids = (items: Item[]) => ({
  files: items.filter((i) => i.type === 'file').map((i) => i.id),
  folders: items.filter((i) => i.type === 'folder').map((i) => i.id),
})
export const can = (role: Role, need: Role) => {
  const order: Role[] = ['viewer', 'downloader', 'editor', 'owner']
  return order.indexOf(role) >= order.indexOf(need)
}
const many = (items: Item[]) => (items.length === 1 ? `“${items[0].name}”` : plural(items.length, 'item'))

export async function moveItems(items: { files: number[]; folders: number[] }, folder: number | null) {
  await post('/items/move', { ...items, folder_id: folder })
  refreshDrive()
}

export function useActions() {
  const navigate = useNavigate()
  const ask = useAsk()
  const quietly = (work: Promise<unknown>) => work.then(refreshDrive).catch(fail)

  const open = (item: Item, list: Item[] = []) => {
    if (item.trashed_at) return
    if (item.type === 'folder') return navigate(`/drive/${item.id}`)
    around.set(list.filter((i) => i.type === 'file').map((i) => i.id))
    const here = new URLSearchParams(location.search)
    here.set('file', String(item.id))
    navigate({ search: here.toString() })
  }
  const download = (items: Item[]) => {
    const { files, folders } = ids(items)
    location.assign(files.length === 1 && !folders.length ? `/api/files/${files[0]}/content` : `/api/download?files=${files}&folders=${folders}`)
  }
  const star = (items: Item[]) => {
    const starred = !items.every((i) => i.starred)
    return quietly(post('/items/star', { ...ids(items), starred }))
  }
  const trash = async (items: Item[]) => {
    try {
      await post('/items/trash', ids(items))
      refreshDrive()
      toast(`Moved ${many(items)} to trash`, 'info', { label: 'Undo', run: () => quietly(post('/items/restore', ids(items))) })
    } catch (e) {
      fail(e)
    }
  }
  const restore = (items: Item[]) =>
    quietly(post('/items/restore', ids(items)).then(() => toast(`Restored ${many(items)}`, 'good')))
  const purge = (items: Item[]) =>
    ask({
      title: `Delete ${many(items)} forever?`, text: 'The encrypted data is erased. This cannot be undone.', confirm: 'Delete forever', danger: true,
      run: async () => {
        const r = await post<{ freed: number }>('/items/purge', ids(items))
        refreshDrive()
        toast(`Deleted. ${size(r.freed)} freed.`, 'good')
      },
    })
  const rename = (item: Item) =>
    ask({
      title: `Rename ${item.type}`, confirm: 'Rename', input: { label: 'Name', value: item.name },
      run: async (name) => {
        await patch(`/${item.type}s/${item.id}`, { name })
        refreshDrive()
      },
    })
  const newFolder = (parent: number | null) =>
    ask({
      title: 'New folder', confirm: 'Create folder', input: { label: 'Name' },
      run: async (name) => {
        await post('/folders', { name, parent_id: parent })
        refreshDrive()
      },
    })

  const menu = (items: Item[], list: Item[] = []): MenuEntry[] => {
    const one = items.length === 1 ? items[0] : null
    const all = (need: Role) => items.every((i) => can(i.role, need))
    if (items.some((i) => i.trashed_at)) {
      return [
        { label: 'Restore', icon: RotateCcw, run: () => restore(items) },
        'line',
        { label: 'Delete forever', icon: Trash2, danger: true, run: () => purge(items) },
      ]
    }
    const starred = items.every((i) => i.starred)
    return [
      one && { label: 'Open', icon: one.type === 'folder' ? FolderOpen : Eye, run: () => open(one, list) },
      all('downloader') && { label: 'Download', icon: Download, run: () => download(items) },
      one && can(one.role, 'owner') && { label: 'Share…', icon: Share2, run: () => overlay.set({ kind: 'share', item: one }) },
      { label: starred ? 'Remove star' : 'Add star', icon: starred ? StarOff : Star, run: () => star(items) },
      all('editor') && 'line',
      one && can(one.role, 'editor') && { label: 'Rename…', icon: Pencil, run: () => rename(one) },
      all('editor') && { label: 'Move to…', icon: FolderInput, run: () => overlay.set({ kind: 'move', items, copy: false }) },
      items.every((i) => i.type === 'file' && can(i.role, 'downloader')) && { label: 'Copy to…', icon: Copy, run: () => overlay.set({ kind: 'move', items, copy: true }) },
      one?.type === 'file' && can(one.role, 'editor') && { label: 'Upload new version…', icon: History, run: () => newVersion(one.id) },
      one?.type === 'folder' && one.owner.me && {
        label: one.scan_excluded ? 'Include in duplicate scan' : 'Skip in duplicate scan', icon: one.scan_excluded ? ScanSearch : CircleOff,
        run: () => quietly(patch(`/folders/${one.id}`, { scan_excluded: !one.scan_excluded })),
      },
      all('editor') && 'line',
      all('editor') && { label: 'Move to trash', icon: Trash2, danger: true, run: () => trash(items) },
    ]
  }
  return { open, download, star, trash, restore, purge, rename, newFolder, menu }
}

// --- choosing and dropping files ------------------------------------------------------------------

function choose(options: { multiple?: boolean; webkitdirectory?: boolean }, done: (files: File[]) => void) {
  const input = document.createElement('input')
  input.type = 'file'
  input.multiple = options.multiple ?? false
  input.webkitdirectory = options.webkitdirectory ?? false
  input.onchange = () => done([...(input.files ?? [])])
  input.click()
}
export const newVersion = (fileId: number) => choose({}, (files) => addUploads(files, null, { target: fileId }))
export const chooseFiles = (folder: number | null) => choose({ multiple: true }, (files) => addUploads(files, folder))
export const chooseFolder = (folder: number | null) =>
  choose({ webkitdirectory: true }, (files) => uploadTree(files.map((file) => ({ file, path: file.webkitRelativePath.split('/').slice(0, -1) })), folder).catch(fail))

/** Recreate the folder structure, then queue the files into it. */
async function uploadTree(entries: { file: File; path: string[] }[], root: number | null) {
  const made = new Map<string, number | null>([['', root]])
  const groups = new Map<number | null, File[]>()
  for (const { file, path } of entries) {
    for (let i = 1; i <= path.length; i++) {
      const key = path.slice(0, i).join('/')
      if (!made.has(key)) {
        const folder = await post<{ id: number }>('/folders', { name: path[i - 1], parent_id: made.get(path.slice(0, i - 1).join('/')) })
        made.set(key, folder.id)
      }
    }
    const id = made.get(path.join('/'))!
    groups.set(id, [...(groups.get(id) ?? []), file])
  }
  if (made.size > 1) refreshDrive()
  groups.forEach((files, id) => addUploads(files, id))
}
export async function dropFiles(data: DataTransfer, folder: number | null) {
  // Entries must be read before the first await: the browser empties the DataTransfer afterwards.
  const roots = [...data.items].map((i) => i.webkitGetAsEntry?.()).filter((e) => !!e)
  if (!roots.length) return addUploads([...data.files], folder)
  const found: { file: File; path: string[] }[] = []
  const walk = async (entry: FileSystemEntry, path: string[]): Promise<void> => {
    if (entry.isFile) {
      found.push({ file: await new Promise<File>((ok, no) => (entry as FileSystemFileEntry).file(ok, no)), path })
      return
    }
    const reader = (entry as FileSystemDirectoryEntry).createReader()
    for (;;) {
      const batch = await new Promise<FileSystemEntry[]>((ok, no) => reader.readEntries(ok, no))
      if (!batch.length) return
      for (const child of batch) await walk(child, [...path, entry.name])
    }
  }
  for (const entry of roots) await walk(entry, [])
  await uploadTree(found, folder)
}

// --- move and copy dialog -------------------------------------------------------------------------

export function MoveDialog() {
  const state = useStore(overlay)
  if (state?.kind !== 'move') return null
  return <MoveBox items={state.items} copy={state.copy} close={() => overlay.set(null)} />
}
function MoveBox({ items, copy, close }: { items: Item[]; copy: boolean; close: () => void }) {
  const tree = useQuery({ queryKey: ['tree'], queryFn: () => get<{ folders: { id: number; parent_id: number | null; name: string }[] }>('/folders/tree').then((r) => r.folders) })
  const [target, setTarget] = useState<number | null>(null)
  const [filter, setFilter] = useState('')
  const { busy, error, run } = useAction()
  const moving = new Set(ids(items).folders)
  const rows: { id: number; name: string; depth: number }[] = []
  const add = (parent: number | null, depth: number) =>
    tree.data?.filter((f) => f.parent_id === parent && !moving.has(f.id)).forEach((f) => {
      if (f.name.toLowerCase().includes(filter.toLowerCase())) rows.push({ id: f.id, name: f.name, depth: filter ? 0 : depth })
      add(f.id, depth + 1)
    })
  add(null, 1)
  const go = () =>
    run(async () => {
      await call('POST', copy ? '/items/copy' : '/items/move', copy ? { files: ids(items).files, folder_id: target } : { ...ids(items), folder_id: target })
      refreshDrive()
      toast(`${copy ? 'Copied' : 'Moved'} ${many(items)}`, 'good')
      close()
    })
  return (
    <Dialog title={`${copy ? 'Copy' : 'Move'} ${many(items)}`} onClose={close}>
      <input className="input" type="search" placeholder="Find a folder" aria-label="Find a folder" value={filter} onChange={(e) => setFilter(e.target.value)} />
      {tree.isPending ? <Bones n={4} height={36} /> : (
        <div role="radiogroup" aria-label="Destination" style={{ maxHeight: 300, overflow: 'auto' }}>
          {!filter && <Choice name="My Drive" on={target === null} pick={() => setTarget(null)} depth={0} />}
          {rows.map((f) => <Choice key={f.id} name={f.name} on={target === f.id} pick={() => setTarget(f.id)} depth={f.depth} />)}
          {filter && !rows.length && <p className="muted">No folder called “{filter}”.</p>}
        </div>
      )}
      {copy && <p className="small muted">A copy shares the same encrypted data, so it uses no extra space.</p>}
      {error && <p className="form-error" role="alert">{error}</p>}
      <div className="actions">
        <button className="btn quiet" onClick={close}>Cancel</button>
        <button className="btn primary" disabled={busy} onClick={go}>{copy ? 'Copy here' : 'Move here'}</button>
      </div>
    </Dialog>
  )
}
const Choice = ({ name, on, pick, depth }: { name: string; on: boolean; pick: () => void; depth: number }) => (
  <button className={`nav ${on ? 'active' : ''}`} role="radio" aria-checked={on} style={{ width: '100%', paddingLeft: 10 + depth * 18 }} onClick={pick}>
    {depth || name !== 'My Drive' ? <Folder size={17} /> : <House size={17} />} <span className="clip">{name}</span>
  </button>
)
