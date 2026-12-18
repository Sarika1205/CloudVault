/** Small external stores: toasts, uploads, theme and the realtime connection. */
import { useSyncExternalStore } from 'react'
import { ApiError, HEADERS, post, get, readError, refresh, refreshDrive } from './api'

export function store<T>(initial: T) {
  let value = initial
  const listeners = new Set<() => void>()
  return {
    get: () => value,
    set(next: T | ((old: T) => T)) {
      value = typeof next === 'function' ? (next as (old: T) => T)(value) : next
      listeners.forEach((l) => l())
    },
    subscribe(l: () => void) {
      listeners.add(l)
      return () => void listeners.delete(l)
    },
  }
}
export function useStore<T>(s: { get: () => T; subscribe: (l: () => void) => () => void }): T {
  return useSyncExternalStore(s.subscribe, s.get)
}

// --- toasts -------------------------------------------------------------------------------------

export interface Toast { id: number; text: string; tone: 'info' | 'good' | 'bad'; action?: { label: string; run: () => void } }
export const toasts = store<Toast[]>([])
let toastId = 0
export function toast(text: string, tone: Toast['tone'] = 'info', action?: Toast['action']) {
  const id = ++toastId
  toasts.set((t) => [...t.slice(-3), { id, text, tone, action }])
  setTimeout(() => dropToast(id), action ? 9000 : 5000)
}
export const dropToast = (id: number) => toasts.set((t) => t.filter((x) => x.id !== id))
export const fail = (e: unknown) => toast(e instanceof Error ? e.message : 'Something went wrong.', 'bad')

// --- theme --------------------------------------------------------------------------------------

export type Theme = 'system' | 'light' | 'dark'
export const theme = store<Theme>((localStorage.getItem('cv-theme') as Theme) || 'system')
export function setTheme(next: Theme) {
  localStorage.setItem('cv-theme', next)
  theme.set(next)
  applyTheme()
}
export function applyTheme() {
  const dark = theme.get() === 'dark' || (theme.get() === 'system' && matchMedia('(prefers-color-scheme: dark)').matches)
  document.documentElement.dataset.theme = dark ? 'dark' : 'light'
}
matchMedia('(prefers-color-scheme: dark)').addEventListener('change', applyTheme)

// --- uploads ------------------------------------------------------------------------------------

export interface Upload {
  key: number
  name: string
  size: number
  sent: number
  state: 'waiting' | 'sending' | 'paused' | 'sealing' | 'done' | 'failed'
  error?: string
  id?: string
  fileId?: number
}
interface Task { file: File; base: string; folder: number | null; target?: number; abort?: AbortController; after?: () => void }
interface Server { id: string; part_size: number; parts: number; received: number[]; status: string; error: string | null; file_id: number | null }

export const uploads = store<Upload[]>([])
const tasks = new Map<number, Task>()
let uploadKey = 0
let active = 0
const PARALLEL_FILES = 2

const change = (key: number, next: Partial<Upload>) =>
  uploads.set((all) => all.map((u) => (u.key === key ? { ...u, ...next } : u)))
const state = (key: number) => uploads.get().find((u) => u.key === key)?.state

/** Queue files. ``base`` is '' for the own drive or '/s/<token>' for a public link. */
export function addUploads(files: File[], folder: number | null, options: { base?: string; target?: number; max?: number; after?: () => void } = {}) {
  const rows = files.map((file): Upload => {
    const key = ++uploadKey
    tasks.set(key, { file, base: options.base ?? '', folder, target: options.target, after: options.after })
    const tooBig = options.max !== undefined && file.size > options.max
    return { key, name: file.name, size: file.size, sent: 0, state: tooBig ? 'failed' : 'waiting', error: tooBig ? 'This file is larger than the server allows.' : undefined }
  })
  uploads.set((all) => [...rows, ...all])
  pump()
}
function pump() {
  while (active < PARALLEL_FILES) {
    const next = [...uploads.get()].reverse().find((u) => u.state === 'waiting')
    if (!next) return
    active++
    change(next.key, { state: 'sending', error: undefined })
    run(next.key)
      .catch((e) => {
        if (state(next.key) === 'sending') change(next.key, { state: 'failed', error: e instanceof Error ? e.message : 'Upload failed.' })
      })
      .finally(() => {
        active--
        pump()
      })
  }
}
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))

async function run(key: number) {
  const task = tasks.get(key)!
  const { file, base } = task
  task.abort = new AbortController()
  const up = await post<Server>(`${base}/uploads`, {
    name: file.name, size: file.size, folder_id: task.folder, file_id: task.target ?? null,
    client_key: `${file.name}:${file.lastModified}`.slice(0, 150),
  })
  change(key, { id: up.id })
  const missing = Array.from({ length: up.parts }, (_, i) => i).filter((i) => !up.received.includes(i))
  const bytes = (i: number) => Math.min(up.part_size, file.size - i * up.part_size)
  let sent = up.received.reduce((sum, i) => sum + bytes(i), 0)
  change(key, { sent })
  const lane = async () => {
    for (let i = missing.shift(); i !== undefined; i = missing.shift()) {
      for (let attempt = 0; ; attempt++) {
        if (state(key) !== 'sending') return
        try {
          const r = await fetch(`/api${base}/uploads/${up.id}/parts/${i}`, {
            method: 'PUT', headers: HEADERS, body: file.slice(i * up.part_size, (i + 1) * up.part_size), signal: task.abort!.signal,
          })
          if (!r.ok) throw await readError(r)
          break
        } catch (e) {
          const final = e instanceof ApiError && e.status >= 400 && e.status < 500 && e.status !== 429
          if (state(key) !== 'sending' || final || attempt >= 6) throw e
          await sleep(Math.min(1000 * 2 ** attempt, 15_000))
        }
      }
      sent += bytes(i)
      change(key, { sent })
    }
  }
  await Promise.all([lane(), lane(), lane()])
  if (state(key) !== 'sending') return
  await post(`${base}/uploads/${up.id}/complete`)
  change(key, { state: 'sealing', sent: file.size })
  // The live connection usually reports the result first; polling covers public links and lost connections.
  for (let wait = 700; state(key) === 'sealing'; wait = Math.min(wait * 1.4, 5000)) {
    await sleep(wait)
    if (state(key) !== 'sealing') return
    const now = await get<Server>(`${base}/uploads/${up.id}`).catch(() => null)
    if (now) settle(up.id, now.status, now.error, now.file_id)
  }
}
function settle(id: string, status: string, error?: string | null, fileId?: number | null) {
  const row = uploads.get().find((u) => u.id === id)
  if (!row || row.state !== 'sealing' || (status !== 'done' && status !== 'failed')) return
  change(row.key, { state: status, error: error ?? undefined, fileId: fileId ?? undefined })
  tasks.get(row.key)?.after?.()
  if (status === 'done') refreshDrive()
}
export function pauseUpload(key: number) {
  change(key, { state: 'paused' })
  tasks.get(key)?.abort?.abort()
}
export function resumeUpload(key: number) {
  change(key, { state: 'waiting', error: undefined })
  pump()
}
export function cancelUpload(key: number) {
  const row = uploads.get().find((u) => u.key === key)
  uploads.set((all) => all.filter((u) => u.key !== key))
  const task = tasks.get(key)
  task?.abort?.abort()
  tasks.delete(key)
  if (row?.id && task && !task.base && !['done', 'sealing'].includes(row.state)) {
    fetch(`/api/uploads/${row.id}`, { method: 'DELETE', headers: HEADERS }).catch(() => {})
  }
}
export const clearUploads = () =>
  uploads.set((all) => all.filter((u) => {
    const keep = !['done', 'failed'].includes(u.state)
    if (!keep) tasks.delete(u.key)
    return keep
  }))
addEventListener('beforeunload', (e) => {
  if (uploads.get().some((u) => ['sending', 'waiting', 'paused'].includes(u.state))) e.preventDefault()
})

// --- realtime -----------------------------------------------------------------------------------

export const live = store(false)
let source: EventSource | null = null
let timer = 0

export function connect() {
  disconnect()
  source = new EventSource('/api/events')
  let opened = false
  source.addEventListener('hello', () => {
    if (!live.get() && opened) refreshDrive() // we may have missed something while away
    opened = true
    live.set(true)
  })
  source.onerror = () => {
    // Regular reconnects take about a second; only a longer gap is worth showing.
    const broken = source
    setTimeout(() => {
      if (broken && source === broken && broken.readyState !== EventSource.OPEN) live.set(false)
    }, 6000)
    if (source?.readyState === EventSource.CLOSED) timer = window.setTimeout(connect, 8000)
  }
  source.onmessage = (message) => {
    const e = JSON.parse(message.data)
    if (e.type === 'drive') refreshDrive()
    else if (e.type === 'duplicates') refresh('duplicates', 'insights')
    else if (e.type === 'comment') refresh('comments', 'activity')
    else if (e.type === 'shared') {
      refreshDrive()
      refresh('teams')
      toast(`${e.by} shared “${e.name}” with you`, 'good')
    } else if (e.type === 'upload') {
      settle(e.id, e.status, e.error, e.file_id)
      if (e.twin) toast(`You already had this exact file as “${e.twin}”. It takes no extra space.`)
    }
  }
}
export function disconnect() {
  clearTimeout(timer)
  source?.close()
  source = null
  live.set(false)
}
