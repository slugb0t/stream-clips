import { describe, expect, it } from 'vitest'
import { decisions, nextOffset } from '../app/utils/feed'

describe('feed decisions', () => {
  it('offers approve and reject on a draft', () => {
    const d = decisions(['approve', 'save', 'reject', 'regen', 'feedback'], 'draft')
    expect([d.yes.action, d.no.action, d.yes.on]).toEqual(['approve', 'reject', false])
  })
  it('takes an approved clip back to drafts and keeps it lit', () => {
    const d = decisions(['save', 'reject', 'unplan', 'done'], 'approved')
    expect([d.yes.action, d.yes.on, d.yes.label, d.no.action]).toEqual(['unplan', true, 'Approved', 'reject'])
  })
  it('drafts a clip without a post, and waits while it loads', () => {
    expect(decisions(['draft_now', 'reject'], null).yes.action).toBe('draft_now')
    const loading = decisions(undefined, 'draft')
    expect([loading.yes.action, loading.no.action]).toEqual([null, null])
  })
  it('shows rejected and posted as done', () => {
    const r = decisions(['approve', 'save'], 'rejected')
    expect([r.yes.action, r.no.on, r.no.action]).toEqual(['approve', true, null])
    expect(decisions(['save'], 'posted').yes).toMatchObject({ on: true, action: null, label: 'Posted' })
  })
  it('steps the next page back by the clips that left the list', () => {
    expect([nextOffset(30, 2), nextOffset(1, 3)]).toEqual([28, 0])
  })
})

describe('feed form', () => {
  it('starts from the saved caption, else the first option, and sends what the clip page sends', async () => {
    const { formFrom, formFields } = await import('../app/utils/feed')
    const f = formFrom({ caption: '', options: ['first', 'second'], hashtags: ['#gta6'], tags: { ticked: ['funny'] } })
    expect([f.caption, f.draft, f.hashtags, f.ticked]).toEqual(['first', 'first', ['#gta6'], ['funny']])
    f.styleAll = true
    expect(formFields(f)).toEqual({ caption: 'first', hashtags: ['#gta6'], draft: 'first', tag: ['funny'], rate_note: '', note: '', style: '1' })
  })
})
