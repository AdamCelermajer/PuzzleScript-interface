import { useState } from 'react'
import { Link } from 'react-router-dom'
import { setWorkbenchToken, workbenchToken } from '../api/client'
import { Button, Card, Input, PageHeader } from '../components/ui'

const TOOLS: { title: string; to: string; description: string }[] = [
  { title: 'Notes', to: '/tools/notes', description: 'Workbench notes, todo and benchmark positioning (docs/notes/*.md).' },
  { title: 'Paper investigation', to: '/tools/papers', description: 'PDF library, underlines, comments and the Codex research copilot.' },
  { title: 'BFS optimal path', to: '/tools/optimal-path', description: 'Breadth-first reference solutions for every level, with replay.' },
]

export function ToolsView() {
  return (
    <div className="mx-auto flex max-w-[860px] flex-col gap-4">
      <PageHeader title="Tools" subtitle="Research utilities." />
      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
        {TOOLS.map((tool) => (
          <Link key={tool.to} to={tool.to} className="text-fg hover:no-underline">
            <Card title={tool.title} className="h-full hover:border-accent">
              <p className="text-[12.5px] text-muted">{tool.description}</p>
            </Card>
          </Link>
        ))}
      </div>
      <TokenField />
    </div>
  )
}

/** Only needed when the workbench API runs with WORKBENCH_TOKEN set. */
function TokenField() {
  const [token, setToken] = useState(workbenchToken)
  const [saved, setSaved] = useState(false)
  return (
    <Card title="API token">
      <p className="text-[12.5px] text-muted">Needed only when the workbench API runs with WORKBENCH_TOKEN. Sent as X-Workbench-Token with every change request; kept in this browser.</p>
      <div className="mt-2 flex items-center gap-2">
        <Input type="password" autoComplete="off" value={token} onChange={(e) => { setToken(e.target.value); setSaved(false) }} placeholder="Not set" className="w-72 font-mono text-[12px]" />
        <Button onClick={() => { setWorkbenchToken(token.trim()); setSaved(true) }}>Save</Button>
        {saved && <span className="text-[11.5px] text-faint">{token.trim() ? 'Saved' : 'Cleared'}</span>}
      </div>
    </Card>
  )
}
