// Small formatting helpers shared by the pages (kept free of Vue so they can be unit tested).

/** The text that goes under a post: caption, then the credit line and hashtags. */
export function composeText(caption: string, tags: string, credit: string): string {
  return [caption.trim(), [credit, tags.trim()].filter(Boolean).join('\n')].filter(Boolean).join('\n\n')
}

/** "12 min ago", "3 h ago", "2 d ago" (as the server's pages say it). */
export function ago(t: number | null | undefined, now: number = Date.now() / 1000): string {
  if (!t) return '-'
  const s = Math.max(0, now - t)
  if (s < 3600) return `${Math.round(s / 60)} min ago`
  if (s < 86400) return `${Math.round(s / 3600)} h ago`
  return `${Math.round(s / 86400)} d ago`
}

/** "Fri 11-20 22:13" in the viewer's time zone. */
export function dayTime(t: number | null | undefined): string {
  if (!t) return '-'
  const d = new Date(t * 1000)
  const day = d.toLocaleDateString('en-US', { weekday: 'short' })
  const p = (n: number) => String(n).padStart(2, '0')
  return `${day} ${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

/** "Today", "Yesterday", "Tomorrow" or "Sun 11-23" for a YYYY-MM-DD day. */
export function dayLabel(day: string, now: Date = new Date()): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day)
  if (!m) return day
  const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]))
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  const diff = Math.round((d.getTime() - today.getTime()) / 86400000)
  if (diff === 0) return 'Today'
  if (diff === -1) return 'Yesterday'
  if (diff === 1) return 'Tomorrow'
  return `${d.toLocaleDateString('en-US', { weekday: 'short' })} ${m[2]}-${m[3]}`
}

/** "3h 05m" */
export function hoursMinutes(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds))
  return `${Math.floor(s / 3600)}h ${String(Math.floor((s % 3600) / 60)).padStart(2, '0')}m`
}

/** "45s ago", "12 min ago" for short ages in seconds. */
export function age(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return '-'
  if (seconds < 90) return `${Math.round(seconds)}s ago`
  if (seconds < 5400) return `${Math.round(seconds / 60)} min ago`
  return `${Math.round(seconds / 3600)} h ago`
}

/** The streamer of a clip id ("example_streamer-321494531040-1795211073300" is example_streamer's): Twitch logins have no dashes. */
export function loginOf(id: string): string {
  return id.split('-')[0] ?? id
}

/** A readable message from a failed request. */
/** How long a Twitch login code still works, from its seconds left. */
export function codeTimeLeft(seconds: number | undefined): string {
  const s = Math.max(0, Math.round(seconds ?? 0))
  if (s < 60) return s > 0 ? 'under a minute' : 'no time'
  const m = Math.round(s / 60)
  return `${m} minute${m === 1 ? '' : 's'}`
}

export function errorText(e: unknown): string {
  const err = e as { data?: { message?: string, error?: string }, statusMessage?: string, message?: string }
  return err?.data?.message || err?.data?.error || err?.statusMessage || err?.message || 'Request failed'
}

export const DEFAULT_FILTERS = { status: 'review', channel: '', sort: 'score' } as const

/** Posts list filters from a route query, falling back to the given ones. */
export function filtersFrom(query: Record<string, unknown>, fallback: { status: string, channel: string, sort: string }) {
  const pick = (k: 'status' | 'channel' | 'sort') => (typeof query[k] === 'string' ? (query[k] as string) : undefined)
  const given = pick('status') !== undefined || pick('channel') !== undefined || pick('sort') !== undefined
  if (!given) return { ...fallback }
  return { status: pick('status') || DEFAULT_FILTERS.status, channel: pick('channel') || '', sort: pick('sort') || DEFAULT_FILTERS.sort }
}

/** The non-default filters, for URLs and API queries. */
export function filterQuery(f: { status: string, channel: string, sort: string }): Record<string, string> {
  const out: Record<string, string> = {}
  if (f.status && f.status !== DEFAULT_FILTERS.status) out.status = f.status
  if (f.channel) out.channel = f.channel
  if (f.sort && f.sort !== DEFAULT_FILTERS.sort) out.sort = f.sort
  return out
}

/** 950, 12.3K, 1.2M (as people write view counts). */
export function compact(n: number | null | undefined): string {
  if (n === null || n === undefined) return '-'
  for (const [div, suf] of [[1e9, 'B'], [1e6, 'M'], [1e3, 'K']] as const) {
    if (n >= div) {
      const v = n / div
      return v < 100 ? `${Number(v.toFixed(1))}${suf}` : `${Math.round(v)}${suf}`
    }
  }
  return String(Math.round(n))
}

/** A media link that downloads (links can carry a ?v= version already). */
export function withDownload(url: string): string {
  return `${url}${url.includes('?') ? '&' : '?'}download=1`
}
