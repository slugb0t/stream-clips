import { describe, expect, it } from 'vitest'
import { ago, age, codeTimeLeft, compact, composeText, dayLabel, errorText, filterQuery, filtersFrom, hoursMinutes, loginOf } from '../app/utils/text'

const DEF = { status: 'review', channel: '', sort: 'score' }

describe('composeText', () => {
  it('puts the credit and hashtags under the caption', () => {
    expect(composeText(' he did WHAT ', '#gta6 #kai', 'via kaicenat')).toBe('he did WHAT\n\nvia kaicenat\n#gta6 #kai')
  })
  it('leaves out empty parts', () => {
    expect(composeText('caption', '', '')).toBe('caption')
    expect(composeText('', '#gta6', '')).toBe('#gta6')
    expect(composeText('', '', '')).toBe('')
  })
})

describe('time helpers', () => {
  it('says how long ago', () => {
    expect(ago(1000, 1000 + 600)).toBe('10 min ago')
    expect(ago(1000, 1000 + 3 * 3600)).toBe('3 h ago')
    expect(ago(1000, 1000 + 2 * 86400)).toBe('2 d ago')
    expect(ago(null)).toBe('-')
  })
  it('formats short ages and durations', () => {
    expect(age(45)).toBe('45s ago')
    expect(age(600)).toBe('10 min ago')
    expect(age(null)).toBe('-')
    expect(hoursMinutes(3 * 3600 + 5 * 60 + 59)).toBe('3h 05m')
    expect(hoursMinutes(-5)).toBe('0h 00m')
  })
})

describe('dayLabel', () => {
  const now = new Date(2026, 10, 21, 1, 15) // Sat Nov 21
  it('names the days around today', () => {
    expect(dayLabel('2026-11-21', now)).toBe('Today')
    expect(dayLabel('2026-11-20', now)).toBe('Yesterday')
    expect(dayLabel('2026-11-22', now)).toBe('Tomorrow')
  })
  it('gives other days a weekday and date', () => {
    expect(dayLabel('2026-11-23', now)).toBe('Mon 11-23')
    expect(dayLabel('2026-11-18', now)).toBe('Wed 11-18')
  })
  it('leaves anything else as it is', () => {
    expect(dayLabel('unplanned', now)).toBe('unplanned')
  })
})

describe('clip ids and errors', () => {
  it('takes the streamer from a clip id', () => {
    expect(loginOf('muvaellaivy-321510031712-1795239703876')).toBe('muvaellaivy')
  })
  it('prefers the server message', () => {
    expect(errorText({ data: { message: 'approve it first' }, message: 'FetchError' })).toBe('approve it first')
    expect(errorText({ data: { error: 'not found' } })).toBe('not found')
    expect(errorText(new Error('offline'))).toBe('offline')
    expect(errorText(undefined)).toBe('Request failed')
  })
})

describe('post filters', () => {
  it('uses the remembered filters when the URL has none', () => {
    expect(filtersFrom({}, { status: 'approved', channel: 'kai', sort: 'new' })).toEqual({ status: 'approved', channel: 'kai', sort: 'new' })
  })
  it('lets the URL win, with defaults for what it leaves out', () => {
    expect(filtersFrom({ channel: 'speed' }, { status: 'approved', channel: 'kai', sort: 'new' })).toEqual({ ...DEF, channel: 'speed' })
  })
  it('ignores non-string query values', () => {
    expect(filtersFrom({ status: ['a', 'b'] }, DEF)).toEqual(DEF)
  })
  it('only puts non-default filters in URLs', () => {
    expect(filterQuery(DEF)).toEqual({})
    expect(filterQuery({ status: 'all', channel: 'kai', sort: 'score' })).toEqual({ status: 'all', channel: 'kai' })
  })
})

describe('compact', () => {
  it('writes view counts as people do', () => {
    expect([950, 12300, 1200000, 250000, 3e9].map(n => compact(n))).toEqual(['950', '12.3K', '1.2M', '250K', '3B'])
    expect(compact(null)).toBe('-')
    expect(compact(1000)).toBe('1K')
  })
})

describe('codeTimeLeft', () => {
  it('says how long a Twitch login code still works', () => {
    expect(codeTimeLeft(1795)).toBe('30 minutes')
    expect(codeTimeLeft(65)).toBe('1 minute')
    expect(codeTimeLeft(20)).toBe('under a minute')
    expect(codeTimeLeft(0)).toBe('no time')
    expect(codeTimeLeft(undefined)).toBe('no time')
  })
})
