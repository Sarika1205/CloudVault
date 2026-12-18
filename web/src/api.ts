import { QueryClient } from '@tanstack/react-query'

export type Role = 'viewer' | 'downloader' | 'editor' | 'owner'
export type Kind = 'image' | 'video' | 'audio' | 'document' | 'archive' | 'code' | 'other'

interface Base {
  id: number
  name: string
  owner: { id: number; name: string; me: boolean }
  role: Role
  created_at: string
  modified_at: string
  trashed_at: string | null
  starred: boolean
  shared: boolean
}
export interface FileItem extends Base {
  type: 'file'
  folder_id: number | null
  size: number
  mime: string
  kind: Kind
  version_id: number
  thumb: boolean
  analysis: 'pending' | 'ready' | 'failed'
  category: string | null
  mark: string
  width: number | null
  height: number | null
  duration: number | null
}
export interface FolderItem extends Base {
  type: 'folder'
  parent_id: number | null
  files: number
  scan_excluded: boolean
}
export type Item = FileItem | FolderItem
export interface Listing {
  files: FileItem[]
  folders: FolderItem[]
  total: number
  next: number | null
  crumbs: { id: number; name: string }[]
  role: Role
}
export interface Details extends FileItem {
  sha256: string
  versions: { id: number; number: number; size: number; at: string; sha256: string; by: string | null; current: boolean }[]
  camera: string | null
  taken_at: string | null
  analysis_error: string | null
  path: { id: number; name: string }[]
  chunks?: { size: number; refs: number; hash: string }[]
  unique_bytes?: number
}
export interface Me {
  id: number
  username: string
  email: string
  name: string
  display_name: string
  email_verified: boolean
  is_admin: boolean
  mfa: boolean
  plan: string
  plan_name: string
  quota: number
  settings: { scan_media: boolean; index_text: boolean; ai_external: boolean; scan_skip_kinds: Kind[] }
  created_at: string
}
export interface Plan { name: string; quota: number; price: number; teams: number; links: number }
export interface Config {
  brand: string
  registration: boolean
  mail: boolean
  require_verification: boolean
  max_upload: number
  ai: string | null
  trash_days: number
  payments: boolean
  plans: Record<string, Plan>
  scanner: boolean
}
export interface DupMember extends FileItem {
  suggested: boolean
  relation: Category
  score: number
  method: string
  location: string
  camera: string | null
  taken_at: string | null
}
export type Category = 'exact' | 'identical' | 'near' | 'similar'
export interface DupGroup {
  id: number
  media: 'image' | 'video' | 'file'
  category: Category
  score: number
  members: DupMember[]
  reclaimable: number
}
export interface Event {
  id: number
  action: string
  target: string
  file_id: number | null
  folder_id: number | null
  meta: Record<string, string | number | boolean>
  at: string
  actor: { id: number; name: string; me: boolean } | null
}
export interface Insights {
  stored: number
  logical: number
  quota: number
  files: number
  chunks: number
  by_kind: { kind: Kind; bytes: number; count: number }[]
  by_folder: { name: string; bytes: number }[]
  largest: FileItem[]
  inactive: FileItem[]
  trash: number
  trash_files: number
  reclaimable: number
  duplicate_files: number
  old_versions: number
  growth: { day: string; logical: number; stored: number }[]
  traffic: { day: string; up: number; down: number }[]
  forecast: { per_day: number; based_on_days: number; days_left: number } | null
}

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string) {
    super(message)
  }
}

export const HEADERS = { 'X-CloudVault': '1' }

export async function readError(r: Response): Promise<ApiError> {
  const data = await r.json().catch(() => null)
  const asleep = r.status >= 502 && r.status <= 504
  return new ApiError(
    r.status,
    data?.error?.code ?? `http_${r.status}`,
    data?.error?.message ?? (asleep ? 'The server is waking up. Try again in a moment.' : 'Something went wrong. Try again.'),
  )
}

export async function call<T = { ok: boolean }>(method: string, path: string, body?: unknown): Promise<T> {
  let r: Response
  try {
    r = await fetch('/api' + path, {
      method,
      headers: body === undefined ? HEADERS : { ...HEADERS, 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch {
    throw new ApiError(0, 'offline', 'No connection. Check your internet and try again.')
  }
  if (!r.ok) throw await readError(r)
  return r.json()
}
export const get = <T,>(path: string) => call<T>('GET', path)
export const post = <T = { ok: boolean }>(path: string, body: unknown = {}) => call<T>('POST', path, body)
export const patch = <T = { ok: boolean }>(path: string, body: unknown) => call<T>('PATCH', path, body)
export const del = <T = { ok: boolean }>(path: string) => call<T>('DELETE', path)

export const queries = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 15_000,
      // A free server needs up to a minute to wake: keep trying on gateway errors, never on real answers.
      retry: (n, e) => n < 8 && e instanceof ApiError && (e.status === 0 || e.status >= 502),
      retryDelay: (n) => Math.min(1000 * 2 ** n, 10_000),
    },
  },
})
export const refresh = (...keys: string[]) => keys.forEach((k) => queries.invalidateQueries({ queryKey: [k] }))
/** Everything that depends on which files exist. */
export const refreshDrive = () => refresh('items', 'file', 'insights', 'duplicates', 'activity', 'tree')

// --- formatting ---------------------------------------------------------------------------------

export function size(n: number): string {
  let v = n
  for (const unit of ['B', 'KB', 'MB', 'GB']) {
    if (v < 1024) return `${unit === 'B' || v >= 100 ? Math.round(v) : v.toFixed(1)} ${unit}`
    v /= 1024
  }
  return `${v.toFixed(1)} TB`
}
export function ago(iso: string): string {
  const s = (Date.now() - new Date(iso).getTime()) / 1000
  if (s < 45) return 'just now'
  if (s < 3600) return `${Math.max(1, Math.round(s / 60))} min ago`
  if (s < 86400) return `${Math.round(s / 3600)} h ago`
  if (s < 604800) return `${Math.round(s / 86400)} d ago`
  return day(iso)
}
export const day = (iso: string) => new Date(iso).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })
export const time = (iso: string) => new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
export function clock(seconds: number): string {
  const s = Math.round(seconds)
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}
export const plural = (n: number, word: string) => `${n.toLocaleString()} ${word}${n === 1 ? '' : 's'}`
export const KIND_LABEL: Record<Kind, string> = {
  image: 'Images', video: 'Videos', audio: 'Audio', document: 'Documents', archive: 'Archives', code: 'Code', other: 'Other',
}
