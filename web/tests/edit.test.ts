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
