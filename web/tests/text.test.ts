import { describe, expect, it } from 'vitest'
import { ago, age, composeText, errorText, filterQuery, filtersFrom, hoursMinutes, loginOf } from '../app/utils/text'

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
