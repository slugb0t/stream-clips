import type { Models } from './types'

// Which icon suits a model, from its name. The first match counts; a model of no known family
// gets the plain chip.
const FAMILIES: [RegExp, string][] = [
  [/qwen|qwq/, 'simple-icons:qwen'],
  [/deepseek/, 'simple-icons:deepseek'],
  [/mi[sx]tral|codestral|devstral|magistral|pixtral/, 'simple-icons:mistralai'],
  [/gemma|gemini/, 'simple-icons:googlegemini'],
  [/kimi|moonshot/, 'simple-icons:kimi'],
  [/\bglm|chatglm|\bz-?ai\b/, 'simple-icons:zdotai'],
  [/minimax/, 'simple-icons:minimax'],
  [/nemotron|nvidia/, 'simple-icons:nvidia'],
  [/claude/, 'simple-icons:claude'],
  [/smollm|smolvlm/, 'simple-icons:huggingface'],
  [/llama(?![.-]?(cpp|server))/, 'simple-icons:meta'] // last: other families' names can contain it
]
const PLAIN = 'lucide:cpu'
/** For nuxt.config.ts: the build only finds icons named in .vue files by itself. */
export const MODEL_ICONS = [PLAIN, ...FAMILIES.map(([, icon]) => icon)]

export function modelIcon(...names: string[]): string {
  for (const name of names) {
    const hit = FAMILIES.find(([re]) => re.test(name.toLowerCase()))
    if (hit) return hit[1]
  }
  return PLAIN
}

export interface SwitchStep { label: string, state: 'done' | 'failed' | 'now' | 'next' }
/** What a running switch has done, is doing and still has to do. */
export function switchSteps(sw: NonNullable<Models['switch']>): SwitchStep[] {
  const stops = sw.stops?.length ? sw.stops.join(' and ') : ''
  if (sw.stage === 'back') return [{ label: `${sw.name} did not get ready`, state: 'failed' }, { label: sw.step, state: 'now' }]
  const at = ['stop', 'start', 'load'].indexOf(sw.stage ?? 'stop')
  return [stops ? `Stop ${stops}` : 'Free the graphics card', `Start ${sw.name}`, 'Load the model']
    .map((label, i) => ({ label, state: i < at ? 'done' : i === at ? 'now' : 'next' }))
}

/** 75 -> "1:15" */
export function clock(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds))
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}
