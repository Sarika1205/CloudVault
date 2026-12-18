import '@fontsource-variable/martian-mono'
import '@fontsource-variable/onest'
import { QueryClientProvider } from '@tanstack/react-query'
import { Component, type ReactNode } from 'react'
import { createRoot } from 'react-dom/client'
import { createBrowserRouter, Navigate, Outlet, RouterProvider, useLocation } from 'react-router-dom'
import { ApiError, queries } from './api'
import { ActivityPage } from './pages/activity'
import { AssistantPage } from './pages/assistant'
import { DrivePage, type View } from './pages/drive'
import { DuplicatesPage } from './pages/duplicates'
import { InsightsPage, OverviewPage } from './pages/insights'
import { AdminPage, TeamsPage } from './pages/people'
import { ForgotPage, Landing, LinkPage, LoginPage, RegisterPage, ResetPage, VerifyPage } from './pages/public'
import { SettingsPage } from './pages/settings'
import { Frame } from './shell'
import { applyTheme } from './stores'
import './styles.css'
import { Empty, Mark, Toasts, useMe } from './ui'

applyTheme()

// A session that ended elsewhere shows up as 401 on any request: look at the account again.
queries.getQueryCache().subscribe((e) => {
  if (e.type === 'updated' && e.action.type === 'error' && e.action.error instanceof ApiError && e.action.error.code === 'login_required') queries.setQueryData(['me'], null)
})

class Guard extends Component<{ children: ReactNode }, { broken: boolean }> {
  state = { broken: false }
  static getDerivedStateFromError = () => ({ broken: true })
  render() {
    return this.state.broken
      ? <Empty title="This page stopped working" actions={<button className="btn primary" onClick={() => location.reload()}>Reload</button>}>Your files are safe. Reload the page to continue.</Empty>
      : this.props.children
  }
}
/** The account decides between the app, the landing page and sign-in. */
function Root() {
  const me = useMe()
  const { pathname, search } = useLocation()
  if (me.isPending || me.isError) return (
    <div className="empty" style={{ minHeight: '100dvh' }}>
      <span className={me.isError ? '' : 'spin'}><Mark value="9c3e71f0a6d25b84" size={64} /></span>
      {me.isError ? <><h2>The server isn’t answering</h2><p>{me.error.message}</p><button className="btn" onClick={() => me.refetch()}>Try again</button></>
        : me.failureCount > 1 && <p role="status">Waking the server. After a quiet period this can take up to a minute.</p>}
    </div>
  )
  if (me.data) return <Guard><Frame /></Guard>
  return pathname === '/' ? <Landing /> : <Navigate to={`/login?next=${encodeURIComponent(pathname + search)}`} replace />
}
function Visitor() {
  const me = useMe()
  const next = new URLSearchParams(useLocation().search).get('next')
  return me.data ? <Navigate to={next && /^\/(?![/\\])/.test(next) ? next : '/'} replace /> : <Outlet />
}
const drive = (view: View, path: string = view) => ({ path, element: <DrivePage view={view} /> })
const router = createBrowserRouter([
  {
    element: <><Outlet /><Toasts /></>,
    errorElement: <Empty title="This page stopped working" actions={<a className="btn primary" href="/">Go to the start</a>}>Your files are safe.</Empty>,
    children: [
      { path: 's/:token', element: <LinkPage /> },
      { path: 'verify', element: <VerifyPage /> },
      { path: 'reset', element: <ResetPage /> },
      { element: <Visitor />, children: [{ path: 'login', element: <LoginPage /> }, { path: 'register', element: <RegisterPage /> }, { path: 'forgot', element: <ForgotPage /> }] },
      {
        path: '/', element: <Root />,
        children: [
          { index: true, element: <OverviewPage /> },
          drive('drive'), drive('drive', 'drive/:folder'), drive('recent'), drive('starred'), drive('shared'), drive('by-me', 'shared-by-me'), drive('trash'), drive('search'),
          { path: 'duplicates', element: <DuplicatesPage /> }, { path: 'assistant', element: <AssistantPage /> }, { path: 'insights', element: <InsightsPage /> }, { path: 'activity', element: <ActivityPage /> },
          { path: 'teams', element: <TeamsPage /> }, { path: 'settings/:tab?', element: <SettingsPage /> }, { path: 'admin', element: <AdminPage /> },
          { path: '*', element: <Empty title="There is nothing at this address" actions={<a className="btn" href="/">Go to the start</a>} /> },
        ],
      },
    ],
  },
])
createRoot(document.getElementById('root')!).render(<QueryClientProvider client={queries}><RouterProvider router={router} /></QueryClientProvider>)
