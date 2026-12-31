import { describe, expect, it } from 'vitest'
import { clock, modelIcon, switchSteps } from '../app/utils/models'

describe('modelIcon', () => {
  it('knows the family from the model or the name', () => {
    expect(modelIcon('Qwen3.8-27B-UD-Q4_K_M')).toBe('simple-icons:qwen')
    expect(modelIcon('Mixtral-8x7B')).toBe('simple-icons:mistralai')
    expect(modelIcon('Meta-Llama-3.1-8B')).toBe('simple-icons:meta')
    expect(modelIcon('DeepSeek-R1-Distill-Llama-8B')).toBe('simple-icons:deepseek')
    expect(modelIcon('default', 'My Gemma box')).toBe('simple-icons:googlegemini')
  })
  it('falls back to a chip', () => {
    expect(modelIcon('phi-4', 'Office PC')).toBe('lucide:cpu')
    expect(modelIcon('llama.cpp', 'llama-server')).toBe('lucide:cpu')
  })
})

describe('switchSteps', () => {
  const sw = { target: 'b', name: 'B', state: 'running' as const, step: 'x', at: 0, now: 0 }
  it('marks what is done, running and left', () => {
    expect(switchSteps({ ...sw, stage: 'start', stops: ['A'] })).toEqual([
      { label: 'Stop A', state: 'done' }, { label: 'Start B', state: 'now' }, { label: 'Load the model', state: 'next' }])
  })
  it('tells when it goes back', () => {
    expect(switchSteps({ ...sw, stage: 'back', step: 'Going back to A' }).at(-1)).toEqual({ label: 'Going back to A', state: 'now' })
  })
})

it('clock shows minutes and seconds', () => {
  expect([clock(4.9), clock(75), clock(-3)]).toEqual(['0:04', '1:15', '0:00'])
})
