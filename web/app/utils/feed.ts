/** One of the two decision buttons on a clip in the feed. `action` null: nothing to do (yet). */
export interface Decision {
  action: string | null
  label: string
  icon: string
  on: boolean
  color: 'success' | 'error' | 'primary'
}

/**
 * The feed's Approve and Reject buttons for a clip, from what its clip page offers (`actions`,
 * undefined while it loads) and its status. Approved: the button stays lit and a tap takes it back
 * to drafts. No draft yet: the first button drafts one. Posted or rejected: lit, no tap action.
 */
export function decisions(actions: string[] | undefined, status: string | null | undefined): { yes: Decision, no: Decision } {
  const a = actions ?? []
  const s = status ?? ''
  const has = (k: string) => (a.includes(k) ? k : null)
  let yes: Decision
  if (s === 'posted') yes = { action: null, label: 'Posted', icon: 'i-lucide-send', on: true, color: 'primary' }
  else if (s === 'approved') yes = { action: has('unplan'), label: 'Approved', icon: 'i-lucide-check', on: true, color: 'success' }
  else if (a.includes('draft_now')) yes = { action: 'draft_now', label: 'Draft', icon: 'i-lucide-sparkles', on: false, color: 'primary' }
  else yes = { action: has('approve'), label: 'Approve', icon: 'i-lucide-check', on: false, color: 'success' }
  const no: Decision = s === 'rejected'
    ? { action: null, label: 'Rejected', icon: 'i-lucide-x', on: true, color: 'error' }
    : { action: has('reject'), label: 'Reject', icon: 'i-lucide-x', on: false, color: 'error' }
  return { yes, no }
}

/** Where the next page of a list starts when `changed` clips here may have left it since it loaded. */
export function nextOffset(loaded: number, changed: number): number {
  return Math.max(0, loaded - changed)
}

/** What is typed for one clip in the feed's sheet, sent with its decisions as the clip page does. */
export interface FeedForm {
  caption: string
  draft: string // the drafted text the caption started from: editing it counts as feedback
  hashtags: string[]
  ticked: string[]
  rateNote: string
  note: string
  styleAll: boolean
}

export function formFrom(p: { caption?: string | null, options?: string[], hashtags?: string[], tags: { ticked: string[] } }): FeedForm {
  const caption = p.caption || p.options?.[0] || ''
  return { caption, draft: caption, hashtags: [...(p.hashtags ?? [])], ticked: [...p.tags.ticked], rateNote: '', note: '', styleAll: false }
}

/** The fields a decision sends (the clip page sends the same ones). */
export function formFields(f: FeedForm): Record<string, unknown> {
  return { caption: f.caption, hashtags: f.hashtags, draft: f.draft, tag: f.ticked, rate_note: f.rateNote, note: f.note, style: f.styleAll ? '1' : '' }
}
