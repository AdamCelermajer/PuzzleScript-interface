import { describe, expect, it } from 'vitest'
import { lastLevelAction, levelCurve } from './compare'

describe('lastLevelAction', () => {
  it('finds the action that completed the last level, not the total action count', () => {
    const row = (action_index: number, levels_completed: number) => JSON.stringify({ action_index, after: { levels_completed, win_levels: 2 } })
    const curve = levelCurve([row(1, 0), row(5, 1), row(9, 2), row(12, 2)].join('\n'))
    expect(lastLevelAction(curve.points)).toBe(9)
    expect(lastLevelAction([{ x: 0, y: 0 }, { x: 4, y: 0 }])).toBeNull()
  })
})
