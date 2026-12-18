/** Questions about the person's own files, answered with quotes and sources. */
import { ArrowUp, FileSearch } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { post, type FileItem } from '../api'
import { useActions } from '../actions'
import { store, useStore } from '../stores'
import { Bones, Mark, useConfig, useMe, useTitle } from '../ui'

interface Answer { answer: string; mode: 'local' | 'ai'; provider: string | null; note: string | null; sources: { n: number; file_id: number; name: string; locator: string; quote: string }[]; files: FileItem[]; links: string[] }
interface Turn { question: string; answer?: Answer; error?: string }
/** Kept while the tab is open, so leaving the page does not lose the conversation. */
const talk = store<Turn[]>([])
const IDEAS = ['How much storage am I using?', 'What are my largest videos?', 'Find invoices from this year', 'Summarise my latest document']

async function ask(question: string) {
  const turn: Turn = { question }
  talk.set((t) => [...t, turn])
  const done = (more: Partial<Turn>) => talk.set((t) => t.map((x) => (x === turn ? { ...x, ...more } : x)))
  try {
    done({ answer: await post<Answer>('/assistant', { question }) })
  } catch (e) {
    done({ error: e instanceof Error ? e.message : 'No answer. Try again.' })
  }
}
export function AssistantPage() {
  useTitle('Assistant')
  const turns = useStore(talk)
  const me = useMe().data!
  const config = useConfig().data
  const actions = useActions()
  const location = useLocation()
  const navigate = useNavigate()
  const [text, setText] = useState('')
  const end = useRef<HTMLDivElement>(null)
  const waiting = turns.some((t) => !t.answer && !t.error)
  useEffect(() => {
    const given = (location.state as { ask?: string } | null)?.ask
    if (given) {
      navigate('.', { replace: true, state: null })
      ask(given)
    }
  }, [location.state])
  useEffect(() => {
    if (turns.length) end.current?.scrollIntoView({ block: 'end', behavior: 'smooth' })
  }, [turns])
  const send = () => {
    if (!text.trim() || waiting) return
    ask(text.trim())
    setText('')
  }
  const external = config?.ai && me.settings.ai_external
  return (
    <div className="talk" style={{ maxWidth: 820, margin: '0 auto' }}>
      <div className="page-head">
        <div><h1>Assistant</h1><p>Finds files and answers from what your documents say, always with the source.</p></div>
        {turns.length > 0 && <button className="btn quiet" onClick={() => talk.set([])}>Start over</button>}
      </div>
      <div className="log" aria-live="polite">
        {!turns.length && (
          <div className="stack" style={{ gap: 18 }}>
            <div className="tools">{IDEAS.map((i) => <button key={i} className="chip" onClick={() => ask(i)}>{i}</button>)}</div>
            <p className="small muted" style={{ maxWidth: '62ch' }}>
              {external ? <>Questions and the matching passages are sent to {config.ai} to write the answer. You can turn this off in <Link to="/settings/privacy">privacy settings</Link>.</>
                : <>Answers are put together on this server by searching your documents. They quote your files word for word; nothing is sent to an AI company.{config?.ai && <> You can allow {config.ai} in <Link to="/settings/privacy">privacy settings</Link> for written answers.</>}</>}
            </p>
          </div>
        )}
        {turns.map((t, i) => (
          <div key={i} className="stack" style={{ gap: 16 }}>
            <p className="q">{t.question}</p>
            {t.error ? <p className="form-error">{t.error}</p> : !t.answer ? <Bones n={3} height={16} /> : (
              <div className="a">
                <p className="text">{t.answer.answer}</p>
                {t.answer.note && <p className="small muted">{t.answer.note}</p>}
                {t.answer.sources.map((s) => (
                  <button key={s.n} className="source" onClick={() => navigate({ search: `?file=${s.file_id}` })}>
                    <span className="tag accent num" style={{ justifySelf: 'start', alignSelf: 'start' }}>{s.n}</span>
                    <span><span style={{ fontWeight: 560 }}>{s.name}</span> <span className="small faint">{s.locator}</span><q>{s.quote}</q></span>
                  </button>
                ))}
                {!!t.answer.files.length && <div className="tools">{t.answer.files.map((f) => <button key={f.id} className="chip" style={{ maxWidth: 300 }} onClick={() => actions.open(f, t.answer!.files)}><Mark value={f.mark} size={18} /><span className="clip">{f.name}</span></button>)}</div>}
                {t.answer.links.includes('/insights') && <Link to="/insights">Open storage insights</Link>}
                <p className="small faint">{t.answer.mode === 'ai' ? `Written by ${t.answer.provider} from the sources above. Check anything important.` : 'Found on this server'}</p>
              </div>
            )}
          </div>
        ))}
        <div ref={end} style={{ scrollMarginBottom: 120 }} />
      </div>
      <form className="composer" onSubmit={(e) => { e.preventDefault(); send() }}>
        <FileSearch size={19} className="faint" style={{ margin: '11px 0 11px 8px' }} />
        <textarea rows={1} value={text} maxLength={1000} placeholder="Ask about your files" aria-label="Ask about your files" onChange={(e) => setText(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send() } }} />
        <button className="btn primary" aria-label="Ask" disabled={!text.trim() || waiting}><ArrowUp size={18} /></button>
      </form>
    </div>
  )
}
