import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, q } from '../api/client'
import { useCatalog } from '../api/hooks'
import type { CatalogJob, ResumeResult } from '../api/types'
import { GameThumb, AgentChip, LevelPips, RunId, StatusDot } from '../components/identity'
import { ProgressText } from '../components/status'
import { Button, Collapsible, ErrorBox, Loading, Notice } from '../components/ui'
import { dateTime, duration, gameName, relativeTime } from '../lib/format'
import { campaignScore, gameHref, levelScoreText, levelText, normalizeRun, optionsText, runHref, type RunView } from '../lib/runs'
import { BaselineDetail } from './BaselineDetail'
import { Calls } from './Calls'
import { CampaignDetail } from './CampaignDetail'
import { Harness2Detail } from './Harness2Detail'

/** One view for every mode: header from the catalog row, body by run kind. */
export function RunDetailView() {
  const id = decodeURIComponent(useParams()['*'] ?? '').replace(/\/+$/, '')
  const catalog = useCatalog(5000)
  const raw = catalog.data?.runs.find((r) => r.id === id)
  const run = raw ? normalizeRun(raw) : null
  const job = catalog.data?.jobs.find((j) => j.id === run?.batch)
  const campaign = run ? run.kind === 'avo' : id.endsWith('/campaign')
  const live = run?.process.tone === 'running'
  // Live queries poll only while the run runs: read everything of the run once more when it ends.
  const client = useQueryClient()
  const wasLive = useRef(live)
  useEffect(() => {
    // The run's own keys, and its rollouts' (Harness² shows `<run>/…` paths).
    const ofRun = (part: unknown) => typeof part === 'string' && (part === id || part.startsWith(`${id}/`))
    if (wasLive.current && !live) client.invalidateQueries({ predicate: (query) => query.queryKey.some(ofRun) })
    wasLive.current = live
  }, [live, id, client])

  if (!id) return <ErrorBox error="No run id in the URL" />
  return (
    <div className="mx-auto flex max-w-[1680px] flex-col gap-5">
      <Link to="/runs" className="text-[12px] text-muted">← Runs</Link>
      {run ? <RunHeader run={run} job={job} /> : catalog.isLoading ? <Loading label="Reading the run catalog…" /> : (
        <div className="flex flex-col gap-1">
          <h1 className="font-mono text-[15px] font-semibold break-all">{id}</h1>
          <Notice tone="warn">This run is not in the current catalog (it may have no artifacts yet). Showing saved artifacts only.</Notice>
        </div>
      )}
      {campaign ? <CampaignDetail key={id} runId={id} live={live} /> : run?.harness === 'harness2' ? <Harness2Detail key={id} runId={id} live={live} /> : <BaselineDetail key={id} runId={id} live={live} notes={run ? run.raw.options?.notes !== false : true} />}
      {(campaign || run?.harness === 'harness2') && (
        <Collapsible title="Model calls (exact): every recorded session of this run">
          <Calls runId={id} live={run?.process.tone === 'running'} />
        </Collapsible>
      )}
    </div>
  )
}

function RunHeader({ run, job }: { run: RunView; job?: CatalogJob }) {
  const raw = run.raw
  const navigate = useNavigate()
  const client = useQueryClient()
  const resume = useMutation({
    mutationFn: () => api.post<ResumeResult>('/runs/resume', { run_id: run.id }),
    onSuccess: (result) => { client.invalidateQueries({ queryKey: ['catalog'] }); navigate(runHref(result.run_id)) },
  })
  const stop = useMutation({
    mutationFn: (jobId: string) => api.post(`/experiments/stop${q({ job: jobId })}`),
    onSettled: () => client.invalidateQueries({ queryKey: ['catalog'] }),
  })
  return (
    <div className="flex flex-col gap-4 rounded-xl border border-line bg-panel p-5 shadow-[var(--shadow)]">
      <div className="flex flex-wrap items-start gap-5">
        <Link to={gameHref(run.game)} className="shrink-0"><GameThumb gameId={run.game} size={88} rounded="rounded-lg" /></Link>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <h1 className="text-[26px] leading-tight font-semibold tracking-[-0.02em]"><Link to={gameHref(run.game)} className="text-fg">{gameName(run.game)}</Link>{levelText(run)}</h1>
            <span className="rounded-md bg-neutral-soft px-1.5 py-px text-[12px] font-medium text-muted">{run.variant}</span>
            <AgentChip agent={run.agent} legacy={run.legacy} />
            <StatusDot status={run.process} />
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-x-5 gap-y-2">
            <LevelPips levels={run.outcome.score} total={run.outcome.total} solved={run.outcome.tone === 'solved'} size="lg" />
            {run.raw.level_score && <span className="text-[13px] text-muted">level {run.raw.level ?? run.startLevel}: {levelScoreText(run.raw.level_score)}</span>}
            <span className="text-[13px] text-muted"><span className="font-medium text-fg">{run.model}</span> · {run.effort}</span>
          </div>
          <RunId id={run.id} className="mt-2" />
        </div>
        <div className="flex items-center gap-2">
          {job?.can_stop && <Button variant="danger" disabled={stop.isPending} onClick={() => window.confirm('Stop the whole batch this run belongs to?') && stop.mutate(job.id)}>Stop batch</Button>}
          {raw.resumable && !raw.resumed_as && (
            <Button disabled={resume.isPending} onClick={() => window.confirm('Resume this run in a new batch? This starts paid model calls.') && resume.mutate()}>
              {run.kind === 'avo' ? 'Resume campaign' : 'Continue run'}
            </Button>
          )}
          {raw.resumed_as && <Link to={runHref(raw.resumed_as)}><Button>Open continuation →</Button></Link>}
        </div>
      </div>
      {(resume.error || stop.error) && <ErrorBox error={resume.error ?? stop.error} />}
      {raw.failure_reason && <Notice tone="warn">{raw.failure_reason}</Notice>}
      <div className="grid grid-cols-2 gap-x-6 gap-y-2 text-[12.5px] md:grid-cols-4 xl:grid-cols-6">
        {run.optimizerModel && <Fact label="Optimizer" value={<span className="break-all">{run.optimizerModel ?? "—"} · {raw.optimizer_effort ?? "—"}</span>} />}
        {run.harness === 'avo' && <Fact label="Score" value={campaignScore(raw.options)} />}
        {run.worldModel && <Fact label="World model" value={run.worldModel} />}
        <Fact label="Progress" value={<ProgressText run={run} />} />
        <Usage runId={run.id} live={run.process.tone === 'running'} activity={run.activity} />
        <Fact label="Wall budget" value={raw.max_wall_seconds === 0 ? 'unlimited' : raw.max_wall_seconds ? `${(raw.max_wall_seconds / 3600).toFixed(1)}h` : '—'} />
        {raw.options && <Fact label="Options" value={optionsText(raw.options) || '—'} />}
        <Fact label="Launched" value={dateTime(run.started)} />
        <Fact label="Last activity" value={`${relativeTime(run.activity)}`} />
        <Fact label="Process source" value={run.process.detail || '—'} />
        {raw.provider && <Fact label="Provider pin" value={raw.provider} />}
        {run.batch && <Fact label="Batch" value={<Link to={`/runs${q({ job: run.batch })}`} className="break-all">{run.batch.split('/').at(-1)}</Link>} />}
        {raw.continued_from && <Fact label="Continued from" value={<Link to={runHref(raw.continued_from)} className="break-all">{raw.continued_from}</Link>} />}
        {raw.log_href && <Fact label="Worker log" value={<a href={raw.log_href} target="_blank" rel="noreferrer">open ↗</a>} />}
      </div>
    </div>
  )
}

/** workbench/record_routes.py /record/usage: summed over every recorded model call of the run. */
interface UsageTotals { calls: number; input: number; output: number; reasoning: number; cached: number
  model_seconds: number; cost_usd: number; priced_calls: number; started: string | null; ended: string | null }

function Usage({ runId, live, activity }: { runId: string; live?: boolean; activity?: number }) {
  const usage = useQuery({
    queryKey: ['usage', runId],
    queryFn: ({ signal }) => api.get<UsageTotals>(`/record/usage${q({ run: runId })}`, signal),
    refetchInterval: live ? 10000 : false,
  })
  const u = usage.data
  if (!u || !u.calls) return null
  // No result.json: a live run counts to now; a stopped one to its last recorded activity, if known.
  const end = u.ended ? Date.parse(u.ended) : live ? Date.now() : activity || null
  const ran = u.started && end && end >= Date.parse(u.started) ? (end - Date.parse(u.started)) / 1000 : null
  const k = (n: number) => n >= 1e6 ? `${(n / 1e6).toFixed(2)}M` : n >= 1e3 ? `${(n / 1e3).toFixed(1)}k` : String(n)
  return <>
    <Fact label="Tokens" value={<span title={`${u.input.toLocaleString()} in (${u.cached.toLocaleString()} cached) · ${u.output.toLocaleString()} out (${u.reasoning.toLocaleString()} thinking)`}>
      {k(u.input)} in · {k(u.output)} out · {u.calls} calls</span>} />
    <Fact label="Time" value={`${ran !== null ? `${duration(ran)} ran${u.ended ? '' : live ? ' so far' : ' (to last activity)'}` : 'run time unknown'} · ${duration(u.model_seconds)} waiting on the model`} />
    <Fact label="Price" value={u.priced_calls ? `$${u.cost_usd.toFixed(u.cost_usd < 1 ? 3 : 2)}${u.priced_calls < u.calls ? ` (${u.priced_calls} of ${u.calls} calls priced)` : ''}` : 'not reported (subscription)'} />
  </>
}

function Fact({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="min-w-0">
      <div className="section-label !text-[10.5px]">{label}</div>
      <div className="break-words">{value}</div>
    </div>
  )
}
