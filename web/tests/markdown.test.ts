import { describe, expect, it } from 'vitest'
import { inline, parse } from '../app/utils/markdown'

describe('markdown', () => {
  it('reads a report: headings, tables, lists and JSON blocks', () => {
    const md = [
      '# Clip pilot, day 6 of 7',
      '',
      'Period: **one** day.',
      '',
      '## Availability per channel',
      '',
      '| Channel | Live | Gaps |',
      '|---|---|---|',
      '| kai | 4.88 h | pdt_jump 1x/1s |',
      '| amy | 0.00 h | - |',
      '',
      '- Triggered 375, ready `151`',
      '- Rated 5',
      '',
      '```',
      '{"samples": 2160}',
      '```',
      '```',
      'not json',
      '```'
    ].join('\n')
    const b = parse(md)
    expect(b.map(x => x.type)).toEqual(['heading', 'p', 'heading', 'table', 'list', 'code', 'code'])
    const t = b[3] as Extract<typeof b[number], { type: 'table' }>
    expect(t.rows.length).toBe(2)
    expect(t.numeric).toEqual([false, true, false])
    expect((b[5] as { json?: unknown }).json).toEqual({ samples: 2160 })
    expect((b[6] as { json?: unknown }).json).toBeUndefined()
    expect(b[2]).toMatchObject({ id: 'availability-per-channel' })
  })

  it('keeps markup as text, never HTML', () => {
    expect(inline('a <b>x</b> **bold** and `c`')).toEqual([
      { t: 'text', s: 'a <b>x</b> ' }, { t: 'bold', s: 'bold' }, { t: 'text', s: ' and ' }, { t: 'code', s: 'c' }
    ])
  })
})
