// The clip editor's timeline maths (kept free of Vue so it can be unit tested). An edit keeps
// parts of the clip: sorted [start, end] pairs in seconds of the uncut clip.

export type Part = [number, number]

const MIN_PART = 0.2 // shorter leftovers are dropped

export function keptLength(parts: Part[]): number {
  return parts.reduce((s, [a, b]) => s + (b - a), 0)
}

/** The parts with [a, b] taken out. */
export function removeRange(parts: Part[], a: number, b: number): Part[] {
  const [lo, hi] = a <= b ? [a, b] : [b, a]
  const out: Part[] = []
  for (const [s, e] of parts) {
    if (e <= lo || s >= hi) {
      out.push([s, e])
      continue
    }
    if (lo - s >= MIN_PART) out.push([s, lo])
    if (e - hi >= MIN_PART) out.push([hi, e])
  }
  return out
}

/** The removed parts between kept ones (not the trimmed start and end). */
export function gaps(parts: Part[]): { a: number, b: number, i: number }[] {
  return parts.slice(1).map((p, i) => ({ a: parts[i]![1], b: p[0], i }))
}

/** Put back the removed part after parts[i]. */
export function restoreGap(parts: Part[], i: number): Part[] {
  if (i < 0 || i + 1 >= parts.length) return parts
  const out = parts.map(p => [...p] as Part)
  out.splice(i, 2, [out[i]![0], out[i + 1]![1]])
  return out
}

/** Start the clip at t, earlier or later than now (parts that end before t go). */
export function trimStart(parts: Part[], t: number): Part[] {
  const out = parts.filter(([, e]) => e - t >= MIN_PART).map(p => [...p] as Part)
  if (out.length) out[0]![0] = Math.max(0, t)
  return out.length ? out : parts
}

/** End the clip at t, earlier or later than now (parts that start after t go). */
export function trimEnd(parts: Part[], t: number, dur: number): Part[] {
  const out = parts.filter(([s]) => t - s >= MIN_PART).map(p => [...p] as Part)
  if (out.length) out[out.length - 1]![1] = Math.min(dur, t)
  return out.length ? out : parts
}

/** The removed stretches over the whole clip: trimmed start, cuts, trimmed end. */
export function removed(parts: Part[], dur: number): Part[] {
  const out: Part[] = []
  let at = 0
  for (const [a, b] of parts) {
    if (a - at > 0.01) out.push([at, a])
    at = b
  }
  if (dur - at > 0.01) out.push([at, dur])
  return out
}

/** Where playback should jump to while previewing the edit: the next kept part when t is in
 * a removed one, 'end' after the last part, null when t is in a kept part. */
export function skipTo(parts: Part[], t: number): number | 'end' | null {
  for (const [a, b] of parts) {
    if (t < a - 0.02) return a
    if (t < b) return null
  }
  return 'end'
}

/** Whether a moment survives the edit. */
export function isKept(parts: Part[], t: number): boolean {
  return parts.some(([a, b]) => t >= a && t < b)
}

/** "0:07.4" */
export function clock(t: number): string {
  const s = Math.max(0, t)
  const m = Math.floor(s / 60)
  return `${m}:${(s - m * 60).toFixed(1).padStart(4, '0')}`
}

export function sameParts(a: Part[], b: Part[]): boolean {
  return a.length === b.length && a.every((p, i) => Math.abs(p[0] - b[i]![0]) < 0.01 && Math.abs(p[1] - b[i]![1]) < 0.01)
}
