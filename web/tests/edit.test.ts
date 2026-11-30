import { describe, expect, it } from 'vitest'
import { clock, gaps, isKept, keptLength, removeRange, removed, restoreGap, sameParts, skipTo, trimEnd, trimStart } from '../app/utils/edit'
import type { Part } from '../app/utils/edit'
import { withDownload } from '../app/utils/text'

const ALL: Part[] = [[0, 12]]

describe('clip editor timeline', () => {
  it('cuts a part out and puts it back', () => {
    const cut = removeRange(ALL, 5, 3)
    expect(cut).toEqual([[0, 3], [5, 12]])
    expect(keptLength(cut)).toBe(10)
    expect(gaps(cut)).toEqual([{ a: 3, b: 5, i: 0 }])
    expect(restoreGap(cut, 0)).toEqual(ALL)
    expect(removeRange(cut, 0, 0.1)).toEqual([[0.1, 3], [5, 12]])
    expect(removeRange(cut, 2.9, 6)).toEqual([[0, 2.9], [6, 12]])
  })
  it('trims both ways', () => {
    const t = trimEnd(trimStart(ALL, 1.5), 10, 12)
    expect(t).toEqual([[1.5, 10]])
    expect(trimStart(t, 0.5)).toEqual([[0.5, 10]]) // moved back out
    expect(trimEnd(t, 11, 12)).toEqual([[1.5, 11]])
    expect(trimStart([[0, 3], [5, 12]], 4)).toEqual([[4, 12]]) // starting inside a cut starts the next part there
    expect(removed([[1, 3], [5, 10]], 12)).toEqual([[0, 1], [3, 5], [10, 12]])
  })
  it('skips removed parts while previewing', () => {
    const p: Part[] = [[1, 3], [5, 10]]
    expect(skipTo(p, 0.2)).toBe(1)
    expect(skipTo(p, 2)).toBeNull()
    expect(skipTo(p, 4)).toBe(5)
    expect(skipTo(p, 10.2)).toBe('end')
    expect(isKept(p, 4)).toBe(false)
    expect(isKept(p, 6)).toBe(true)
  })
  it('formats and compares', () => {
    expect(clock(7.44)).toBe('0:07.4')
    expect(clock(65.2)).toBe('1:05.2')
    expect(sameParts([[0, 1]], [[0.001, 1]])).toBe(true)
    expect(sameParts([[0, 1]], [[0, 2]])).toBe(false)
    expect(withDownload('/media/a.mp4?v=3')).toBe('/media/a.mp4?v=3&download=1')
    expect(withDownload('/media/a.mp4')).toBe('/media/a.mp4?download=1')
  })
})

import { deletePart, merged, moveEdge, offsets, partAt, rulerStep, shortClock, splitAt, toEdited, toSource } from '../app/utils/edit'

describe('timeline in edited time', () => {
  const p: Part[] = [[1, 3], [5, 10]]
  it('maps between edited and uncut time', () => {
    expect(offsets(p)).toEqual([0, 2])
    expect(toSource(p, 0)).toBe(1)
    expect(toSource(p, 2.5)).toBe(5.5)
    expect(toSource(p, 99)).toBe(10)
    expect(toEdited(p, 0.5)).toBe(0)
    expect(toEdited(p, 4)).toBe(2) // in a cut: where the next part starts
    expect(toEdited(p, 6)).toBe(3)
    expect(toEdited(p, 11)).toBe(7)
    expect(partAt(p, 4)).toBe(-1)
    expect(partAt(p, 5)).toBe(1)
  })
  it('splits at the playhead and deletes a part, closing the gap', () => {
    const s = splitAt(ALL, 4)!
    expect(s).toEqual([[0, 4], [4, 12]])
    expect(splitAt(ALL, 0.1)).toBeNull()
    expect(splitAt(p, 4)).toBeNull()
    const d = deletePart(splitAt(s, 8)!, 1)
    expect(d).toEqual([[0, 4], [8, 12]])
    expect(keptLength(d)).toBe(8)
    expect(deletePart([[0, 12]], 0)).toEqual([[0, 12]])
    expect(merged(s)).toEqual([[0, 12]])
    expect(merged(d)).toEqual(d)
  })
  it('moves an edge only as far as the neighbours and the shortest clip allow', () => {
    expect(moveEdge(p, 1, 'start', 2, 12, 3)).toEqual([[1, 3], [3, 10]]) // stops at the part before
    expect(moveEdge(p, 0, 'end', 6, 12, 3)).toEqual([[1, 5], [5, 10]])
    expect(moveEdge(p, 1, 'end', 20, 12, 3)).toEqual([[1, 3], [5, 12]]) // the clip's end
    expect(moveEdge(p, 0, 'start', -4, 12, 3)).toEqual([[0, 3], [5, 10]])
    expect(moveEdge(p, 1, 'end', 5.1, 12, 3)).toEqual([[1, 3], [5, 6]]) // kept at 3 s in all
    expect(moveEdge([[0, 4]], 0, 'end', 1, 12, 3)).toEqual([[0, 3]])
  })
  it('labels the ruler', () => {
    expect(rulerStep(30)).toBe(2)
    expect(rulerStep(200)).toBe(0.5)
    expect(rulerStep(1)).toBe(60)
    expect(shortClock(5)).toBe('0:05')
    expect(shortClock(65)).toBe('1:05')
    expect(shortClock(2.5)).toBe('0:02.5')
  })
})
