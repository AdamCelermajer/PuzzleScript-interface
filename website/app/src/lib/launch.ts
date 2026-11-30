import type { Agent, AgentId, Effort, Harness, HarnessOption, HarnessOptions, PreviewRun, RunRequest } from '../api/types'
import { optionsText, type RunView } from './runs'

/**
 * One harness in the form. Choice and bool options hold a list: picking several values
 * launches one matched run per value (driver controller + agent = Baseline and Baseline · agent).
 */
export type OptionField = number | string | (string | boolean)[]
export interface HarnessForm {
  on: boolean
  values: Record<string, OptionField>
}

export interface LaunchForm {
  /** Keyed by harness id (harnesses/registry.py). */
  harnesses: Record<string, HarnessForm>
  agents: AgentId[]
  models: string[]
  efforts: Effort[]
  games: string[]
  /** '' = same as the player model. */
  optimizerModel: string
  /** '' = same as the player effort. */
  optimizerEffort: Effort | ''
  repeats: number
  parallel: number
  unlimitedWall: boolean
  wallHours: number
  provider: string
  label: string
}

export const DEFAULT_FORM: LaunchForm = {
  harnesses: {},
  agents: [],
  models: [],
  efforts: ['medium'],
  games: [],
  optimizerModel: '',
  optimizerEffort: '',
  repeats: 1,
  parallel: 1,
  unlimitedWall: true,
  wallHours: 4,
  provider: '',
  label: '',
}

export const isMulti = (option: HarnessOption) => option.kind === 'bool' || option.choices.length > 0

function harnessForm(harness: Harness, saved: HarnessForm | undefined): HarnessForm {
  const values: Record<string, OptionField> = {}
  for (const option of harness.options) {
    const kept = saved?.values[option.name]
    const fits = kept !== undefined && Array.isArray(kept) === isMulti(option)
    values[option.name] = fits ? kept : isMulti(option) ? [option.default as string | boolean] : (option.default as number | string)
  }
  return { on: saved?.on ?? false, values }
}

/** The saved form with every registered harness: new ones off (the first one on in a fresh form), removed ones dropped. */
export function withHarnesses(form: LaunchForm, harnesses: Harness[]): LaunchForm {
  const fresh = !Object.keys(form.harnesses).length
  return {
    ...form,
    harnesses: Object.fromEntries(harnesses.map((harness, index) => {
      const entry = harnessForm(harness, form.harnesses[harness.id])
      return [harness.id, fresh && index === 0 ? { ...entry, on: true } : entry]
    })),
  }
}

/** Enabled harnesses, one request entry per combination of multi-valued options. */
export function harnessChoices(form: LaunchForm, harnesses: Harness[]): RunRequest['harnesses'] {
  const choices: RunRequest['harnesses'] = []
  for (const harness of harnesses) {
    const entry = form.harnesses[harness.id]
    if (!entry?.on) continue
    let combos: HarnessOptions[] = [{}]
    for (const option of harness.options) {
      const value = entry.values[option.name] ?? option.default
      const values = Array.isArray(value) ? value : [value]
      combos = combos.flatMap((combo) => values.map((v) => ({ ...combo, [option.name]: v })))
    }
    choices.push(...combos.map((options) => ({ id: harness.id, options })))
  }
  return choices
}

export const usesOptimizer = (form: LaunchForm, harnesses: Harness[]) =>
  harnesses.some((harness) => harness.optimizer && form.harnesses[harness.id]?.on)

/** Provider pinning only applies to OpenRouter models on opencode/bare/lean-loop (workbench/runs.py validate_request). */
export function providerPinApplies(f: Pick<LaunchForm, 'agents' | 'models'>): boolean {
  return f.agents.length > 0 && f.agents.every((a) => a === 'opencode' || a === 'opencode-lean' || a === 'bare' || a === 'lean-loop') && f.models.length > 0 && f.models.every((m) => m.startsWith('openrouter/'))
}

/** Build the RunRequest. The API rejects optimizer fields when no selected harness has an optimizer, so they are omitted. */
export function buildRunRequest(f: LaunchForm, harnesses: Harness[]): RunRequest {
  const request: RunRequest = {
    harnesses: harnessChoices(f, harnesses),
    agents: [...f.agents],
    models: [...f.models],
    efforts: [...f.efforts],
    games: [...f.games],
    repeats: f.repeats,
    parallel: f.parallel,
    max_wall_seconds: f.unlimitedWall ? 0 : Math.max(1, Math.round(f.wallHours * 3600)),
  }
  if (usesOptimizer(f, harnesses)) {
    if (f.optimizerModel) request.optimizer_model = f.optimizerModel
    if (f.optimizerEffort) request.optimizer_effort = f.optimizerEffort
  }
  if (f.provider.trim() && providerPinApplies(f)) request.provider = f.provider.trim()
  if (f.label.trim()) request.label = f.label.trim()
  return request
}

/** workbench/runs.py RunRequest.harnesses max_length. */
export const MAX_HARNESS_CHOICES = 6

/** Problems the user can fix before asking the API for a preview. */
export function formProblems(f: LaunchForm, harnesses: Harness[]): string[] {
  const problems: string[] = []
  const on = harnesses.filter((harness) => f.harnesses[harness.id]?.on)
  if (!on.length) problems.push('Choose at least one harness')
  const choices = harnessChoices(f, harnesses).length
  if (choices > MAX_HARNESS_CHOICES) problems.push(`The harness options make ${choices} harness variants; one launch takes at most ${MAX_HARNESS_CHOICES}. Pick fewer option values or launch in parts.`)
  for (const harness of on) {
    for (const option of harness.options) {
      const value = f.harnesses[harness.id].values[option.name]
      if (Array.isArray(value) && !value.length) problems.push(`Choose at least one ${harness.label} ${option.name.replaceAll('_', ' ')}`)
    }
  }
  if (!f.agents.length) problems.push('Choose at least one agent')
  if (!f.models.length) problems.push('Choose at least one model')
  if (!f.efforts.length) problems.push('Choose at least one effort')
  if (!f.games.length) problems.push('Choose at least one game')
  if (!f.unlimitedWall && !(f.wallHours > 0)) problems.push('Wall time must be positive, or switch on unlimited')
  return problems
}

/**
 * Upper bound of the matrix size before the API drops incompatible agent × model pairs:
 * games × harness choices × agent-model pairs × efforts × repeats.
 */
export function estimateRuns(f: LaunchForm, agents: Agent[], harnesses: Harness[]): number {
  const known = new Map(agents.map((a) => [a.id, a]))
  let pairs = 0
  for (const agent of f.agents) {
    const entry = known.get(agent)
    for (const model of f.models) if (!entry || modelFitsAgent(entry, model)) pairs += 1
  }
  return f.games.length * harnessChoices(f, harnesses).length * pairs * f.efforts.length * f.repeats
}

/** Mirrors workbench/agent_catalog.py model_provider + model_error membership check. */
export function modelProvider(model: string): string {
  if (model.startsWith('openrouter/')) return 'openrouter'
  if (model.startsWith('nanogpt/')) return 'nanogpt'
  if (model.startsWith('vast/')) return 'vast'
  if (/^claude-[a-z]+-\d+(?:-\d+)*$/.test(model)) return 'anthropic'
  if (/^(?:gemini|claude|gpt-oss)-[a-z0-9.-]+-(?:low|medium|high)$/.test(model)) return 'google'
  return 'openai'
}

export function modelFitsAgent(agent: Pick<Agent, 'providers' | 'models'>, model: string): boolean {
  if (agent.models.some((m) => m.id === model)) return true
  return agent.providers.includes(modelProvider(model))
}

/** Player and optimizer models of past runs, most recently started first, without repeats. */
export function recentModels(runs: Pick<RunView, 'model' | 'optimizerModel' | 'started'>[]): string[] {
  const seen = new Set<string>()
  for (const run of [...runs].sort((a, b) => b.started - a.started)) {
    for (const model of [run.model, run.optimizerModel]) if (model && model !== '—') seen.add(model)
  }
  return [...seen]
}

/** Stable key so the Launch button only enables for the request that was previewed. */
export const requestKey = (request: RunRequest) => JSON.stringify(request)

/** Group preview rows by game for display, keeping API order inside each game. */
export function groupPreview(rows: PreviewRun[]): [string, PreviewRun[]][] {
  const groups = new Map<string, PreviewRun[]>()
  for (const row of rows) groups.set(row.game_id, [...(groups.get(row.game_id) ?? []), row])
  return [...groups]
}

/** Human summary of a preview row's options and wall budget. */
export const budgetText = (row: Pick<PreviewRun, 'options' | 'max_wall_seconds'>) => optionsText(row.options, row.max_wall_seconds)
