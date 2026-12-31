// Shapes of the JSON the review site's API (streamclips/api.py) returns.

export interface Tag { key: string, label: string }
export interface Review { t: number, verdict: string, label: string, badge: string, tags: string[], text: string, page: string }
export interface ChatLine { t: number, time: string, name: string, text: string }
export interface Platform { key: string, label: string, state: string | null, url: string, auto: boolean, at: number | null, error: string, publish_action: string | null }
export interface TwitchClip { title?: string, views?: number, url?: string, rank?: number, clipped_by?: string }

export interface PostItem {
  id: string
  login: string
  media_onset: number
  duration_s: number
  peak_ratio: number | null
  peak_unique: number | null
  source: string
  twitch_clip: TwitchClip | null
  video_url: string
  clean_url: string
  thumb_url: string
  page: string
  video_deleted: boolean
  status: string | null
  status_by?: string
  status_at?: number
  options?: string[]
  caption?: string | null
  hashtags?: string[]
  post_text?: string
  rating?: number | null
  rating_reason?: string | null
  score?: number | null
  plan_day?: string | null
  slot?: string | null
  error?: string | null
  signal?: string
  verdict?: string | null
  status_label?: string | null
}

export interface PostFilters { status: string, channel: string, sort: string }

export interface PostsList {
  items: PostItem[]
  count: number
  offset: number
  more: boolean
  counts: Record<string, number>
  logins: string[]
  tabs: Tag[]
  sorts: Tag[]
  filters: PostFilters
  shortlist: Shortlist | null
  /** {login: Twitch avatar url} for the streamers in this page of the list */
  avatars?: Record<string, string>
}

/** The day's shortlist: only the best clips of each day wait for review. */
export interface Shortlist { per_day: number }

export interface PostDetail extends PostItem {
  safety: { verdict: 'clear' | 'unsure' | 'nudity' | 'failed', label: string, what: string, at: number } | null
  transcript: string
  caption_text: string
  why: Record<string, string>
  nav: { prev: string | null, next: string | null, pos: number | null, total: number, label: string }
  tags: { good: Tag[], bad: Tag[], ticked: string[], last: Review | null }
  chat: ChatLine[]
  history: { t: number, text: string }[]
  posting: Platform[]
  done: boolean
  done_at: number | null
  instagram_ready: boolean
  limits: { max_caption_chars: number, max_tags: number }
  credit: string
  download_name: string
  purge_label: string
  purged_at: number | null
  actions: string[]
  lookback_h: number
  status_by_label: string
  held: boolean
  results: ClipResults | null
  edit: EditSummary | null
  can_edit: boolean
}

/** A clip edited on the site (editor.py), as the clip page shows it. */
export interface EditSummary {
  state: string | null
  error: string | null
  duration_s: number | null
  original_s: number
}

/** The clip editor page (GET /api/edit/<id>). */
export interface ClipEdit {
  id: string
  login: string
  page: string
  duration: number
  fps: number
  min_len: number
  max_segments: number
  max_mb: number | null
  blocked: string
  state: string | null
  error: string | null
  edited_dur: number | null
  edit: { segments: [number, number][], texts: Record<string, string>, layout: string | null }
  base_url?: string
  base_layout?: string
  mb_per_s?: number | null
  lines?: { i: number, start: number, end: number, text: string, original: string }[]
  layout_now?: { key: string, label: string }
  layouts?: { key: string, label: string, ok: boolean, why: string, shown: boolean }[]
  posted_on?: string[]
}

/** Thumbnails and sound wave for the editor's timeline (editor.timeline). Frame k of the strip shows
 * the uncut clip at k / rate seconds; peaks are loudness 0 to 1, peaks_per_s a second. */
export interface ClipTimeline {
  url: string
  frames: number
  rate: number
  w: number
  h: number
  gpu: boolean
  peaks_per_s: number
  peaks: number[]
}

export interface ClipEditResult {
  ok: boolean
  message: string
  edit: ClipEdit | null
}

/** One entry of a clip's numbers on one platform (analytics.py). */
export interface StatSnap {
  id: number
  platform: string
  t: number
  posted_at: number | null
  views: number | null
  likes: number | null
  comments: number | null
  shares: number | null
  reposts: number | null
  saves: number | null
  avg_watch_s: number | null
  full_watch_pct: number | null
  source: string
  engagement: number
  age_h: number
  counted: boolean
}
export interface ReadResult {
  platform: string | null
  views: number | null
  likes: number | null
  comments: number | null
  shares: number | null
  reposts: number | null
  saves: number | null
  avg_watch_s: number | null
  full_watch_pct: number | null
  note?: string
}
export interface StatRead { id: number, status: 'queued' | 'reading' | 'done' | 'failed', hint: string | null, error: string, result: Partial<ReadResult>, created_at: number }
export interface PlatformKey { key: string, label: string }
export interface ClipResults {
  platforms: PlatformKey[]
  latest: Record<string, StatSnap>
  history: StatSnap[]
  reads: StatRead[]
  posted_day: string
  posted_on: string[]
  due: boolean
  min_age_h: number
}
export interface ResultTile { key: string, label: string, clips: number, views: number, median_views: number, engagement: number, best: number, compared: number }
export interface ResultGroup { name: string, clips: number, median_views: number, lift: number | null, score: number, enough: boolean }
export interface ResultPlatform { key: string, label: string, views: number | null, likes: number | null, comments: number | null, shares: number | null, reposts: number | null, saves: number | null, engagement: number, age_h: number, counted: boolean, hold: number | null, auto: boolean }
export interface ResultClip { id: string, login: string, caption: string, posted_at: number | null, duration: number, category: string, score: number | null, views: number, best: string, platforms: ResultPlatform[], thumb: string | null }
export interface DueClip { id: string, login: string, posted_at: number, platforms: string[], early: boolean, thumb: string | null }
export interface ResultLibraryClip extends Omit<ResultClip, 'views'> { views: number | null, needs: string[] }
export interface Results {
  library?: { items: ResultLibraryClip[], total: number, page: number, pages: number, streamers: string[] }
  platforms: PlatformKey[]
  platform: string | null
  days: number | null
  tiles: ResultTile[]
  overall_median_views: number
  counted: number
  clips: number
  groups: Record<'streamer' | 'category' | 'tag' | 'length' | 'spike' | 'time', ResultGroup[]>
  top: ResultClip[]
  bottom: ResultClip[]
  recent: ResultClip[]
  due: DueClip[]
  auto_platforms: string[]
  steering: { active: boolean, counted: number, min: number, min_age_h: number }
}

export interface ActionResult { ok: boolean, message: string, next?: string | null }
export interface PostActionResult extends ActionResult { post: PostDetail | null }

export interface PlanItem { id: string, login: string, slot: string | null, status: string, status_label: string, thumb: string, caption: string, done: boolean }
export interface StreamState { login: string, state: string, label: string, viewers: number | null }
export interface Warning { kind: string, title: string, text: string, clip?: string }
export interface Disk { raw_gb: number, raw_quota_gb: number, media_used_gb: number }
export interface Run { run_id: string, started_at: number, planned_end: number, ended_at: number | null, day: number }

/** First steps of a new install: the owner's own Twitch app and login, then the first streamers. */
/** A Twitch login started from the site: the code to approve while pending, then the result. */
export interface LoginFlow {
  state: 'idle' | 'pending' | 'ok' | 'error'
  user_code?: string
  verification_uri?: string
  expires_in?: number
  client_id?: string
  user_login?: string | null
  error?: string
}

export interface Setup {
  app: boolean
  login: boolean
  login_error: string | null
  /** The Client ID a login uses: from clips.toml, or the one pasted for the last login */
  client_id: string
  client_id_source: 'config' | 'saved' | ''
  login_flow: LoginFlow
  streamers: number
  config_path: string
  done: boolean
}

export interface Today {
  day: string
  now: number
  plan: { count: number, min: number, max: number, goal_enabled: boolean, slots: string[], autopick_at: string, items: PlanItem[] }
  automation: Automation
  autopost: Autopost
  counts: Record<string, number>
  clips_24h: number
  shortlist: Shortlist | null
  recording: StreamState[]
  waiting: StreamState[]
  slots: number
  health: { services: Record<string, boolean>, twitch_auth: boolean }
  warnings: Warning[]
  disk: Disk
  run: Run | null
  run_days: number
  stats_due: number
  setup: Setup
}

export interface QueueItem {
  id: string
  login: string
  slot: string
  status: string
  status_label: string
  states: string[]
  thumb: string
  video: string
  download_name: string
  text: string
  due: boolean
  best_on: string
}
export interface Queue {
  goal_enabled: boolean
  days: { day: string, label: string, items: QueueItem[] }[]
  done_7d: number
  min_per_day: number
  max_per_day: number
  slots: string[]
  autopick_at: string
  auto_on: string[]
  autopost: Autopost
}

/** Posting while away (Settings page): settings plus whether it is on right now. */
export interface Autopost {
  mode: 'off' | 'away' | 'always'
  per_day: number
  pick_at: string
  away_after_h: number
  platforms: string[]
  /** when each clip goes out while it is on, sorted, one per clip */
  times: string[]
  away: boolean
  on: boolean
  last_decision: number | null
  away_at: number | null
  connected: { key: string, label: string, ready: boolean }[]
  modes: Record<string, string>
  plan_min: number
  plan_at: string
  /** the times new plans take right now: its own while it is on, else the usual ones */
  plan_slots: string[]
  /** the usual posting times (posts.slots) */
  slots: string[]
  /** automatic posts at least this many minutes apart */
  gap_min: number
  max_per_day: number
}

export interface StyleNote {
  id: number
  t: number
  text: string
  /** the clip it was written on, '' when added on the Settings page */
  clip: string
  /** among the newest ones the caption model is given */
  in_use: boolean
}

export interface ConfigGroup {
  title: string
  icon: string
  rows: { label: string, value: string, key: string }[]
}

export type ServerValue = number | string | string[]
export interface ServerField { key: string, label: string, kind: 'integer' | 'number' | 'time' | 'tags' | 'times', min: number | null, max: number | null, unit: string, help: string, step: number, value: ServerValue, baseline: ServerValue, overridden: boolean }
export interface ServerSettings { revision: string, timezone: string, quality: string[], cut_mode: string, groups: { title: string, icon: string, description: string, fields: ServerField[] }[] }
export interface ServerChange { key: string, label: string, before: ServerValue, after: ServerValue, reset: boolean, timing: string }
export interface SettingsData {
  server?: ServerSettings
  setup: Setup
  connections: { key: string, label: string, configured: boolean, enabled: boolean, use: string }[]
  automation: Automation
  goal: PostingGoal
  autopost: Autopost
  style: { used: number, items: StyleNote[] }
  config: ConfigGroup[]
  config_path: string
}

export interface ModelServer {
  id: string
  name: string
  model: string
  vision: boolean
  source: 'file' | 'own' | 'added'
  address: string
  state: 'ready' | 'loading' | 'away' | 'off'
  problem: string
  switchable: boolean
}

export interface Models {
  choice: string
  servers: ModelServer[]
  using: string | null
  switch: {
    target: string
    name: string
    state: 'running' | 'done' | 'failed'
    stage?: 'stop' | 'start' | 'load' | 'back'
    stops?: string[]
    step: string
    error?: string
    at: number
    now: number
    usual_s?: number | null
  } | null
}

export interface Automation {
  enabled: boolean
  recording: boolean
  processing: boolean
  drafting: boolean
  publishing: boolean
  discovery: boolean
}

export interface PostingGoal {
  enabled: boolean
  min: number
  max: number
  autopick: boolean
  limit: number
}

export interface Streamer {
  login: string
  name: string
  state: string
  state_label: string
  tone: string
  live: boolean
  viewers: number
  title: string
  mode: string
  picked: boolean
  skipped: boolean
  covered_s: number
  clips_24h: number
  taste: { approved: number, rejected: number, factor: number, budget: number, text: string, audience: { clips: number, weight: number | null, share: number } }
  cam: string
  frame: string | null
  asked: string | null
  actions: { swap: string[], skip: boolean, clear: boolean, measure: boolean }
  categories: Category[]
  added: { at: number | null, by: string }
  profile: Profile
}
/** A Twitch category (game) a streamer is recorded in. */
export interface Category {
  id: string
  name: string
  short?: string
  tag?: string
  /** Twitch box art, from the category search and the top categories */
  box_art?: string
}
export interface CategoryInUse extends Category {
  short: string
  tag: string
  default: boolean
  streamers: string[]
}
export interface Removing {
  login: string
  name: string
  since: number
  time: string
}
export interface Streamers {
  streamers: Streamer[]
  removing: Removing[]
  max_streamers: number
  default_category: Category | null
  categories: CategoryInUse[]
  setup: Setup
  slots: number
  used: number
  poll_s: number
  modes: (Tag & { hint: string })[]
  learned: { n_good: number, n_bad: number, good: (Tag & { n: number })[], bad: (Tag & { n: number })[] }
}

export interface ChannelStatus {
  login: string
  state: string
  label: string
  game: string | null
  viewers: number | null
  desired: boolean
  quality: string | null
  last_segment_age_s: number | null
  last_chat_age_s: number | null
  latency_s: number | null
  /** the categories they are recorded in */
  categories: string[]
  /** live and not recording: Record can give this stream a slot */
  record: boolean
  /** their Twitch display name */
  name: string
  /** stream title (live) or the last one */
  title: string
  /** set to Priority on the Streamers page */
  priority: boolean
  profile: Profile
}
/** Who is recording, and who stops when Record takes a slot and the app picks (empty: a slot is
 * free, or everyone recording was picked by you, so the new stream would wait). */
export interface Slots {
  max: number
  used: number
  recording: string[]
  stops: string
}
/** A watched streamer's Twitch profile and their last week, from the monitor's checks. */
export interface Profile {
  avatar?: string
  twitch_name?: string
  /** Twitch broadcaster type: "partner", "affiliate" or "" */
  partner?: string
  followers?: number | null
  followers_t?: number | null
  /** when the current stream started (live only) */
  live_since?: number | null
  last_live?: number | null
  hours_7d?: number
  streams_7d?: number
  avg_viewers_7d?: number
  peak_viewers_7d?: number
}
export interface Status {
  now: number
  run: Run | null
  run_days: number
  timezone: string
  heartbeats_age_s: Record<string, number | null>
  auth: { ok?: boolean }
  channels: ChannelStatus[]
  candidates_24h: Record<string, number>
  oldest_queued_age_s: number | null
  disk: Disk
  slots: Slots
}

export type Tone = 'success' | 'info' | 'warning' | 'error' | 'neutral'
/** One chat spike inside an hour's "N chat spikes found" row. */
export interface SpikeItem {
  id: number
  t: number
  time: string
  login: string
  who: string
  ratio: number
  flags: string[]
  outcome: string
  link: string
}
/** One event in plain words (eventlog.describe). Chat spikes and disk clean-ups come as one row
 * per hour with the events inside in `children`. */
export interface EventItem {
  id: number
  t: number
  time: string
  day: string
  login: string
  kind: string
  data: unknown
  group: string
  icon: string
  tone: Tone
  title: string
  text: string
  link: string
  routine: boolean
  who: string
  /** hour rows: the time of the first event inside */
  first?: string
  children?: (SpikeItem | { id: number, t: number, time: string, kind: string, data: unknown })[]
  logins?: { login: string, who: string, n: number }[]
}
export interface EventsData {
  streamers?: { value: string, label: string }[]
  scan_limited?: boolean
  items: EventItem[]
  groups: { key: string, label: string, icon: string, n_24h: number }[]
  tones: { key: Tone, label: string }[]
  hidden_routine: number
  routine: boolean
  group: string
  outcomes: Record<string, { label: string, tone: Tone }>
  glossary: { term: string, icon: string, text: string }[]
}

export interface CandCard {
  id: string
  login: string
  status: string
  preset: string
  thumb: string
  media_onset: number | null
  duration_s: number
  peak_ratio: number | null
  verdict: string | null
  badge: string | null
}
export interface ReviewList {
  sample: { day: number, done: number, total: number, items: CandCard[] } | null
  items: CandCard[]
  statuses: string[]
  logins: string[]
  filters: { status: string, channel: string }
}
export interface Candidate {
  id: string
  login: string
  status: string
  status_reason: string
  preset: string
  media_onset: number | null
  duration_s: number
  files: { video: string, clean: string, srt: string, post_text: string, snippet: string, thumb: string } | null
  purged_at: number | null
  purge_note: string
  transcript: string
  caption_text: string
  chat: ChatLine[]
  reviews: Review[]
  tags: { good: Tag[], bad: Tag[], ticked: string[] }
  next: string | null
  newer: string | null
  story: boolean
  has_post: boolean
  details: { label: string, value: string }[]
  opened_at: number
}

export interface EvalItem { id: string, login: string, t_start: number, time: string, verdict: string | null }
export interface Evals { items: EvalItem[], rated: number, timezone: string }
export interface EvalDetail {
  id: string
  login: string
  t_start: number
  time: string
  video: string | null
  rule: string
  last: { verdict: string, note: string, t: number } | null
  next: string | null
  opened_at: number
}

/** The headline of a pilot report, read from its JSON file. */
export interface ReportSummary {
  title: string
  start: number | null
  end: number | null
  generated_at: number | null
  ok: boolean | null
  problems: number
  triggered: number | null
  ready: number | null
  accepted: number | null
  rejected: number | null
}
export interface ReportFile { path: string, folder: string, name: string, kind: string, size: number, mtime: number, url: string, summary?: ReportSummary | null }

/** The Twitch account check before adding a streamer. */
export interface TwitchUser {
  ok: boolean
  error?: string
  login?: string
  name?: string
  id?: string
  type?: string
  created?: string
  description?: string
  live?: { game_id: string, game: string, viewers: number, title: string } | null
  last_category?: Category | null
  watched?: boolean
  removing?: boolean
  removed_before?: boolean
}
export interface RemovalPreview {
  login: string
  clips: number
  posts: number
  posted: number
  rendering: number
  gb: number
}

/** One streamer on the Find streamers page (scout.py), suggested or watched. */
export interface ScoutScorePart { key: string, label: string, weight: number, value: number, points: number }
export interface ScoutCard {
  login: string
  name: string
  image: string
  type: string
  score: number
  score_parts?: ScoutScorePart[]
  hours: number
  days: number
  viewers: number
  moments: number
  moments_per_h: number | null
  top_clip: { id: string, views: number, title: string } | null
  free_share: number | null
  /** other: the scouted category they are live in, when it is not this tab's */
  live: { viewers: number, title: string, other: string | null } | null
  last_seen: number | null
  removed_before: boolean
  why: string[]
  quiet?: boolean
  beaten_by?: number
  /** watched streamers: recorded when live in this tab's category */
  recorded_here?: boolean
}

/** A category Find streamers scouts: one tab each. */
export interface ScoutCategory {
  id: string
  name: string
  label: string
}

export interface Scout {
  score_model: { key: string, label: string, weight: number }[]
  score_cohort: number
  /** the tab shown: one of scouted */
  category: string | null
  /** its first look at Twitch's top clips has not run yet */
  sweeping: boolean
  scouted: ScoutCategory[]
  max_scouted: number
  /** what the watched streamers were live in last, for quick picks */
  streamer_games: Category[]
  days: number
  label: string
  early: boolean
  sampled_h: number
  min_hours: number
  sampling_since: number | null
  updated_at: number | null
  clips_at: number | null
  error: { t: number, error: string } | null
  slots: number
  considered: number
  suggestions: ScoutCard[]
  watched: ScoutCard[]
  hidden: { login: string, name: string, at: number }[]
  default_category: Category | null
  categories: Category[]
  full: boolean
}
