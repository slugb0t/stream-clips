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

// -- the timeline: laid out in time of the edited clip -------------------------------------------
// Parts sit side by side, so taking one out closes the gap (as in CapCut and iMovie). Two parts
// may touch after a split; the server joins touching parts when it saves.

/** Where each part starts in the edited clip, in seconds. */
export function offsets(parts: Part[]): number[] {
  const out: number[] = []
  let at = 0
  for (const [a, b] of parts) {
    out.push(at)
    at += b - a
  }
  return out
}

/** A moment of the edited clip in the uncut one. */
export function toSource(parts: Part[], e: number): number {
  let at = 0
  for (const [a, b] of parts) {
    if (e < at + (b - a)) return a + Math.max(0, e - at)
    at += b - a
  }
  return parts.length ? parts[parts.length - 1]![1] : 0
}

/** A moment of the uncut clip in the edited one; in a removed stretch, where the next part starts. */
export function toEdited(parts: Part[], t: number): number {
  let at = 0
  for (const [a, b] of parts) {
    if (t < a) return at
    if (t < b) return at + t - a
    at += b - a
  }
  return at
}

/** The part a moment of the uncut clip is in, or -1. */
export function partAt(parts: Part[], t: number): number {
  return parts.findIndex(([a, b]) => t >= a && t < b)
}

/** The parts with the one that t is in split at t; null when t is outside them or too close to an end. */
export function splitAt(parts: Part[], t: number): Part[] | null {
  const i = parts.findIndex(([a, b]) => t - a >= MIN_PART && b - t >= MIN_PART)
  if (i < 0) return null
  const out = parts.map(p => [...p] as Part)
  out.splice(i, 1, [parts[i]![0], t], [t, parts[i]![1]])
  return out
}

/** The parts without parts[i] (never the last one left). */
export function deletePart(parts: Part[], i: number): Part[] {
  if (parts.length < 2 || i < 0 || i >= parts.length) return parts
  return parts.filter((_, k) => k !== i).map(p => [...p] as Part)
}

/** Move the start or end of parts[i] to t, as far as the neighbouring parts, the clip's own ends,
 * a minimal part and the shortest allowed clip (minLen) let it. */
export function moveEdge(parts: Part[], i: number, edge: 'start' | 'end', t: number, dur: number, minLen: number): Part[] {
  const p = parts[i]
  if (!p) return parts
  const others = keptLength(parts) - (p[1] - p[0])
  const need = Math.max(MIN_PART, minLen - others) // the shortest this part may get
  const out = parts.map(q => [...q] as Part)
  if (edge === 'start') {
    const lo = i > 0 ? parts[i - 1]![1] : 0
    const hi = p[1] - need
    if (hi < lo) return parts
    out[i]![0] = Math.min(Math.max(t, lo), hi)
  } else {
    const hi = i < parts.length - 1 ? parts[i + 1]![0] : dur
    const lo = p[0] + need
    if (lo > hi) return parts
    out[i]![1] = Math.min(Math.max(t, lo), hi)
  }
  return out
}

/** Touching parts joined into one, as the server saves them. */
export function merged(parts: Part[]): Part[] {
  const out: Part[] = []
  for (const [a, b] of parts) {
    const last = out[out.length - 1]
    if (last && a - last[1] < 0.05) last[1] = b
    else out.push([a, b])
  }
  return out
}

/** Ruler steps in seconds: the smallest that leaves at least `minPx` between labels. */
export function rulerStep(pxPerS: number, minPx = 56): number {
  for (const s of [0.5, 1, 2, 5, 10, 15, 30, 60]) {
    if (s * pxPerS >= minPx) return s
  }
  return 120
}

/** "0:05" for the ruler. */
export function shortClock(t: number): string {
  const s = Math.max(0, Math.round(t * 10) / 10)
  const m = Math.floor(s / 60)
  const rest = s - m * 60
  return `${m}:${(Number.isInteger(rest) ? String(rest) : rest.toFixed(1)).padStart(Number.isInteger(rest) ? 2 : 4, '0')}`
}
