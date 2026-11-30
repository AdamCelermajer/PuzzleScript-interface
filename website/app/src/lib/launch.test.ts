import { describe, expect, it } from 'vitest'
import type { Agent, Harness, PreviewRun } from '../api/types'
import {
  DEFAULT_FORM, budgetText, buildRunRequest, estimateRuns, formProblems, harnessChoices, groupPreview, modelFitsAgent,
  modelProvider, recentModels, withHarnesses, type LaunchForm,
} from './launch'

const agents: Agent[] = [
  { id: 'codex', label: 'Codex CLI', providers: ['openai'], models: [{ id: 'gpt-5.6-sol', label: 'gpt-5.6-sol', provider: 'openai' }], efforts: ['low'], ready: true, missing: [] },
  { id: 'opencode', label: 'OpenCode', providers: ['openrouter', 'nanogpt'], models: [], efforts: ['low'], ready: true, missing: [] },
]
const option = (name: string, kind: 'int' | 'str' | 'bool', value: number | string | boolean, choices: string[] = []) =>
  ({ name, flag: `--${name}`, kind, default: value, help: '', choices, minimum: null, maximum: null })
// Mirrors harnesses/registry.py.
const harnesses: Harness[] = [
  { id: 'agentic', label: 'Baseline', description: '', optimizer: false, artifact: '', restart: 'continue',
    options: [option('max_steps', 'int', 200), option('notes', 'bool', false)] },
  { id: 'avo', label: 'AVO', description: '', optimizer: true, artifact: 'campaign', restart: 'resume',
    options: [option('max_evaluations', 'int', 8), option('world_model_mode', 'str', 'final-only', ['final-only', 'between-hypotheses'])] },
]
const form = (over: Partial<LaunchForm> = {}, on: Record<string, Record<string, unknown>> = { agentic: {} }): LaunchForm => {
  const base = withHarnesses({ ...DEFAULT_FORM, harnesses: { agentic: { on: false, values: {} } } }, harnesses)
  for (const [id, values] of Object.entries(on)) base.harnesses[id] = { on: true, values: { ...base.harnesses[id].values, ...values } as never }
  return { ...base, agents: ['codex'], models: ['gpt-5.6-sol'], games: ['ps_modality-v1'], ...over }
}

describe('harness choices', () => {
  it('turns on the first harness in a fresh form and fills option defaults', () => {
    const fresh = withHarnesses(DEFAULT_FORM, harnesses)
    expect(fresh.harnesses.agentic).toEqual({ on: true, values: { max_steps: 200, notes: [false] } })
    expect(fresh.harnesses.avo.on).toBe(false)
  })

  it('expands multi-valued options into matched entries', () => {
    const choices = harnessChoices(form({}, { agentic: { notes: [false, true] }, avo: { world_model_mode: ['final-only', 'between-hypotheses'] } }), harnesses)
    expect(choices).toEqual([
      { id: 'agentic', options: { max_steps: 200, notes: false } },
      { id: 'agentic', options: { max_steps: 200, notes: true } },
      { id: 'avo', options: { max_evaluations: 8, world_model_mode: 'final-only' } },
      { id: 'avo', options: { max_evaluations: 8, world_model_mode: 'between-hypotheses' } },
    ])
  })
})

describe('buildRunRequest', () => {
  it('omits optimizer fields when no selected harness has an optimizer (API returns 400 otherwise)', () => {
    const request = buildRunRequest(form({ optimizerModel: 'gpt-6-astra' }), harnesses)
    expect(request.optimizer_model).toBeUndefined()
    expect(request.harnesses).toEqual([{ id: 'agentic', options: { max_steps: 200, notes: false } }])
    expect(buildRunRequest(form({ optimizerModel: 'gpt-6-astra' }, { avo: {} }), harnesses).optimizer_model).toBe('gpt-6-astra')
  })

  it('sends 0 for unlimited wall time and seconds otherwise', () => {
    expect(buildRunRequest(form({ unlimitedWall: true }), harnesses).max_wall_seconds).toBe(0)
    expect(buildRunRequest(form({ unlimitedWall: false, wallHours: 1.5 }), harnesses).max_wall_seconds).toBe(5400)
  })

  it('only pins a provider for OpenRouter models on opencode/bare', () => {
    expect(buildRunRequest(form({ provider: 'deepinfra' }), harnesses).provider).toBeUndefined()
    const pinned = buildRunRequest(form({ agents: ['opencode'], models: ['openrouter/qwen/qwen3.8-27b'], provider: ' deepinfra ' }), harnesses)
    expect(pinned.provider).toBe('deepinfra')
  })
})

describe('matrix preview helpers', () => {
  it('estimates games × harness choices × fitting pairs × efforts × repeats', () => {
    const f = form({ agents: ['codex', 'opencode'], models: ['gpt-5.6-sol', 'openrouter/qwen/qwen3.8-27b'], efforts: ['low', 'high'], repeats: 2, games: ['a', 'b'] },
      { agentic: {}, avo: { world_model_mode: ['final-only', 'between-hypotheses'] } })
    // 2 games × (1 + 2) × 2 fitting pairs × 2 efforts × 2 repeats
    expect(estimateRuns(f, agents, harnesses)).toBe(48)
  })

  it('mirrors the API model/provider membership check', () => {
    expect(modelProvider('claude-sonnet-5-5')).toBe('anthropic')
    expect(modelProvider('gemini-3.8-flash-high')).toBe('google')
    expect(modelProvider('nanogpt/qwen/x')).toBe('nanogpt')
    expect(modelProvider('vast/q3.8-27b-fp8')).toBe('vast')
    expect(modelFitsAgent(agents[0], 'openrouter/qwen/qwen3.8-27b')).toBe(false)
    expect(modelFitsAgent(agents[1], 'nanogpt/qwen/qwen3.8-27b')).toBe(true)
  })

  it('reports missing selections before calling the API', () => {
    expect(formProblems(withHarnesses(DEFAULT_FORM, harnesses), harnesses)).toEqual(['Choose at least one agent', 'Choose at least one model', 'Choose at least one game'])
    expect(formProblems(form({}, { avo: { world_model_mode: [] } }), harnesses)).toContain('Choose at least one AVO world model mode')
    expect(formProblems({ ...form(), harnesses: {} }, harnesses)).toContain('Choose at least one harness')
  })

  it('flags more harness variants than the API takes in one launch (workbench/runs.py max 6)', () => {
    const modes = ['a', 'b', 'c', 'd', 'e', 'f', 'g']
    const wide: Harness[] = [{ ...harnesses[1], options: [option('world_model_mode', 'str', 'a', modes)] }]
    expect(formProblems(form({}, { avo: { world_model_mode: modes } }), wide).some((p) => p.includes('7 harness variants'))).toBe(true)
    expect(formProblems(form({}, { avo: { world_model_mode: modes.slice(0, 6) } }), wide).some((p) => p.includes('harness variants'))).toBe(false)
  })

  it('groups preview rows by game and describes options', () => {
    const row = (game: string, harness: string): PreviewRun => ({
      harness, variant: harness, agent: 'codex', model: 'm', optimizer_model: null, effort: 'low', optimizer_effort: null, game_id: game,
      repeat: 1, match_id: 'match-0001', backend_url: '', command: [],
      options: harness === 'avo' ? { max_evaluations: 8, world_model_mode: 'final-only' } : { max_steps: 200, notes: true },
      max_wall_seconds: harness === 'avo' ? 7200 : 0,
    })
    const groups = groupPreview([row('a', 'agentic'), row('b', 'avo'), row('a', 'avo')])
    expect(groups.map(([g, rows]) => [g, rows.length])).toEqual([['a', 2], ['b', 1]])
    expect(budgetText(row('a', 'agentic'))).toBe('max steps 200 · notes · unlimited wall')
    expect(budgetText(row('a', 'avo'))).toBe('max evaluations 8 · world model mode final-only · 2h wall')
  })
})

describe('recentModels', () => {
  it('lists player and optimizer models newest first without repeats', () => {
    const runs = [
      { model: 'openrouter/qwen/qwen3.8-27b', optimizerModel: null, started: 1 },
      { model: 'nanogpt/qwen/qwen3.8-flash', optimizerModel: 'openrouter/anthropic/claude-opus-4.8', started: 3 },
      { model: 'openrouter/qwen/qwen3.8-27b', optimizerModel: null, started: 2 },
      { model: '—', optimizerModel: null, started: 4 },
    ]
    expect(recentModels(runs)).toEqual(['nanogpt/qwen/qwen3.8-flash', 'openrouter/anthropic/claude-opus-4.8', 'openrouter/qwen/qwen3.8-27b'])
  })
})
