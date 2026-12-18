/** Timeline of everything that happened to the person's files. */
import { useInfiniteQuery } from '@tanstack/react-query'
import {
  Copy, Download, FilePlus2, FolderPlus, History, Link2, Link2Off, MessageSquare, Pencil, RotateCcw, Share2, ShieldAlert, ShieldCheck, Sparkles, Trash2, UserMinus, UsersRound, FolderInput, type LucideIcon,
} from 'lucide-react'
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { day, get, type Event } from '../api'
import { Bones, Empty, Failed, useTitle } from '../ui'

const ACTIONS: Record<string, [LucideIcon, string]> = {
  'file.uploaded': [FilePlus2, 'uploaded'], 'file.received': [FilePlus2, 'added through a link'], 'version.added': [History, 'uploaded a new version of'], 'version.restored': [History, 'restored an earlier version of'],
  'file.renamed': [Pencil, 'renamed'], 'folder.renamed': [Pencil, 'renamed the folder'], 'folder.created': [FolderPlus, 'created the folder'],
  'file.moved': [FolderInput, 'moved'], 'folder.moved': [FolderInput, 'moved the folder'], 'file.copied': [Copy, 'copied'],
  'file.trashed': [Trash2, 'moved to trash'], 'folder.trashed': [Trash2, 'moved to trash the folder'], 'file.restored': [RotateCcw, 'restored'], 'folder.restored': [RotateCcw, 'restored the folder'],
  'file.purged': [Trash2, 'deleted forever'], 'folder.purged': [Trash2, 'deleted forever the folder'], 'trash.emptied': [Trash2, 'emptied the trash:'],
  'file.downloaded': [Download, 'downloaded'], 'link.downloaded': [Download, 'downloaded through a link'], 'file.verified': [ShieldCheck, 'checked and found intact'], 'file.damaged': [ShieldAlert, 'checked and found damaged'],
  'comment.added': [MessageSquare, 'commented on'], shared: [Share2, 'shared'], unshared: [UserMinus, 'stopped sharing'], 'link.created': [Link2, 'created a link to'], 'link.revoked': [Link2Off, 'turned off a link to'],
  'duplicates.cleaned': [Sparkles, 'cleaned up duplicates:'], 'team.created': [UsersRound, 'created the team'], 'team.joined': [UsersRound, 'added a person to the team'], 'team.deleted': [UsersRound, 'deleted the team'],
}
export function sentence(e: Event, short = false) {
  const who = e.actor ? (e.actor.me ? 'You' : e.actor.name) : 'A visitor'
  const [, words] = ACTIONS[e.action] ?? [null, e.action.replace('.', ' ')]
  const extra = e.meta.old ? ` (was “${e.meta.old}”)` : e.meta.with ? ` with ${e.meta.with}` : ''
  return <><b style={{ fontWeight: 570 }}>{who}</b> {words.replace(/:$/, '')}{words.endsWith(':') ? ' ' : short ? '' : ' '}{!short && <span style={{ overflowWrap: 'anywhere' }}>{e.target}</span>}{extra}</>
}
export function EventRow({ event }: { event: Event }) {
  const go = useNavigate()
  const Icon = ACTIONS[event.action]?.[0] ?? History
  const gone = /purged|emptied/.test(event.action)
  const to = gone ? null : event.file_id ? `?file=${event.file_id}` : event.folder_id ? `/drive/${event.folder_id}` : null
  return (
    <li>
      <span className="dot"><Icon size={17} /></span>
      {to ? <button onClick={() => go(to)} style={{ textAlign: 'left' }}>{sentence(event)}</button> : <span>{sentence(event)}</span>}
      <time className="small faint num" dateTime={event.at}>{new Date(event.at).toLocaleTimeString(undefined, { timeStyle: 'short' })}</time>
    </li>
  )
}
export function ActivityPage() {
  useTitle('Activity')
  const [others, setOthers] = useState(false)
  const list = useInfiniteQuery({
    queryKey: ['activity', others], initialPageParam: 0,
    queryFn: ({ pageParam }) => get<{ events: Event[]; next: number | null }>(`/activity?${others ? 'others=1&' : ''}${pageParam ? `before=${pageParam}` : ''}`),
    getNextPageParam: (last) => last.next,
  })
  const events = list.data?.pages.flatMap((p) => p.events) ?? []
  const days = new Map<string, Event[]>()
  for (const e of events) days.set(day(e.at), [...(days.get(day(e.at)) ?? []), e])
  const today = day(new Date().toISOString())
  return (
    <div className="timeline">
      <div className="page-head">
        <h1>Activity</h1>
        <div className="seg" role="group" aria-label="Whose activity">
          <button aria-pressed={!others} onClick={() => setOthers(false)}>Everyone</button><button aria-pressed={others} onClick={() => setOthers(true)}>Other people</button>
        </div>
      </div>
      {list.isPending ? <Bones /> : list.isError ? <Failed error={list.error} retry={() => list.refetch()} /> : !events.length ? (
        <Empty title={others ? 'Nobody else has done anything yet' : 'No activity yet'}>{others ? 'When people you share with open, change or download your files, it shows here.' : 'Uploads, changes, shares and downloads appear here as they happen.'}</Empty>
      ) : [...days].map(([title, rows]) => <section key={title}><h2>{title === today ? 'Today' : title}</h2><ul>{rows.map((e) => <EventRow key={e.id} event={e} />)}</ul></section>)}
      {list.hasNextPage && <button className="btn" style={{ marginTop: 14 }} disabled={list.isFetchingNextPage} onClick={() => list.fetchNextPage()}>Show older</button>}
    </div>
  )
}
