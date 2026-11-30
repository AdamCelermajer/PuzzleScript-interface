import { Component, type ReactNode } from 'react'
import { useLocation } from 'react-router-dom'

/** A render error shows its message instead of a blank page; any navigation (path or query) clears it. */
class ErrorBoundary extends Component<{ resetKey: string; children: ReactNode }, { error: unknown }> {
  state: { error: unknown } = { error: null }
  static getDerivedStateFromError(error: unknown) { return { error } }
  componentDidUpdate(previous: { resetKey: string }) {
    if (previous.resetKey !== this.props.resetKey && this.state.error !== null) this.setState({ error: null })
  }
  render() {
    if (this.state.error === null) return this.props.children
    const message = this.state.error instanceof Error ? this.state.error.message : String(this.state.error)
    return (
      <div className="mx-auto flex max-w-[900px] flex-col gap-2 p-6 text-[13px]">
        <div className="font-semibold">This page failed to render.</div>
        <pre className="rounded-lg border border-bad/30 bg-bad-soft px-3 py-2 whitespace-pre-wrap break-words text-bad">{message}</pre>
        <a href={window.location.href}>Reload the page</a>
      </div>
    )
  }
}

export function RouteErrorBoundary({ children }: { children: ReactNode }) {
  return <ErrorBoundary resetKey={useLocation().key}>{children}</ErrorBoundary>
}
