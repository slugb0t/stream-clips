<script setup lang="ts">
import { usePlaybackBoost } from '~/composables/usePlaybackBoost'
import { useEventListener, useMediaQuery } from '@vueuse/core'
import type { PostActionResult, PostDetail, PostFilters, PostItem, PostsList } from '~/utils/types'
import { ago, errorText, filterQuery, filtersFrom, withDownload } from '~/utils/text'
import { decisions, formFields, formFrom, nextOffset, type Decision, type FeedForm } from '~/utils/feed'

// The Posts list as a full screen feed, one clip at a time. Scroll or swipe up for
// the next; Approve and Reject on the right; caption, chat and details in a sheet. Same list,
// filters and actions as Posts and the clip page, which stay as they are to compare.
definePageMeta({ layout: false })

const route = useRoute()
const router = useRouter()
const api = useApi()
const toast = useToast()
const { shareVideo, canShareFiles, sharing } = useShare()
const wide = useMediaQuery('(min-width: 1024px)')
const filters = reactive<PostFilters>(filtersFrom(route.query, savedFilters()))
const PAGE = 30
const NEAR = 1 // videos kept loaded on each side of the one playing (phones limit how many decode at once)

const items = ref<PostItem[]>([])
const list = ref<PostsList | null>(null)
const loading = ref(false)
const error = ref('')
const avatars = ref<Record<string, string>>({})
let changed = 0 // clips decided here since the list loaded: they may have left it, so the next page starts earlier

async function load(next = false) {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    const offset = next ? nextOffset(items.value.length, changed) : 0
    const res = await $fetch<PostsList>('/api/posts', { query: { ...filterQuery(filters), offset, limit: PAGE } })
    list.value = res
    avatars.value = { ...avatars.value, ...(res.avatars ?? {}) }
    if (next) {
      const seen = new Set(items.value.map(i => i.id))
      items.value = [...items.value, ...res.items.filter(i => !seen.has(i.id))]
    } else {
      items.value = res.items
      changed = 0
    }
  } catch (e) {
    error.value = errorText(e)
  } finally {
    loading.value = false
  }
}

// -- which clip is on screen --------------------------------------------------------------------
const scroller = ref<HTMLElement | null>(null)
const active = ref(0) // items.length: the end card
const current = computed(() => items.value[active.value] ?? null)
function onScroll() {
  const el = scroller.value
  if (!el) return
  const i = Math.min(items.value.length, Math.round(el.scrollTop / Math.max(1, el.clientHeight)))
  if (i !== active.value) active.value = i
  if (i > 0) hint.value = false
}
function go(i: number) {
  const el = scroller.value
  if (!el || i < 0 || i > items.value.length) return
  el.scrollTo({ top: i * el.clientHeight, behavior: 'smooth' })
}
const near = (i: number) => Math.abs(i - active.value) <= NEAR

// -- video --------------------------------------------------------------------------------------
const videos = shallowReactive(new Map<string, HTMLVideoElement>())
const playback = usePlaybackBoost(() => videos.get(current.value?.id ?? ''))
const { boosting } = playback
function setVideo(id: string, el: unknown) {
  if (el instanceof HTMLVideoElement) videos.set(id, el)
  else videos.delete(id)
}
const muted = ref(true) // phones only autoplay muted videos; one tap on the sound button turns it on
const paused = ref(false)
const progress = ref(0)
const soundBlocked = ref(false)

async function playActive(restart = true) {
  await nextTick()
  const id = current.value?.id
  for (const [k, v] of videos) {
    if (k !== id) v.pause()
  }
  const v = id ? videos.get(id) : undefined
  progress.value = 0
  if (!v) return
  if (restart) v.currentTime = 0
  v.muted = muted.value
  try {
    await v.play()
  } catch {
    if (v.muted) return // not allowed even muted (low power mode): the play button shows
    v.muted = true // sound needs a tap on this phone: play muted and say so
    muted.value = true
    soundBlocked.value = true
    await v.play().catch(() => {})
  }
}
function togglePlay() {
  const v = current.value ? videos.get(current.value.id) : undefined
  if (!v) return
  if (v.paused) v.play().catch(() => {})
  else v.pause()
}
function toggleMute() {
  muted.value = !muted.value
  soundBlocked.value = false
  const v = current.value ? videos.get(current.value.id) : undefined
  if (v) {
    v.muted = muted.value
    if (v.paused) v.play().catch(() => {})
  }
}
function onTime(e: Event, id: string) {
  if (id !== current.value?.id) return
  const v = e.target as HTMLVideoElement
  progress.value = v.duration ? v.currentTime / v.duration : 0
}
function seek(e: PointerEvent) {
  const v = current.value ? videos.get(current.value.id) : undefined
  const bar = e.currentTarget as HTMLElement
  if (!v || !v.duration || (e.type === 'pointermove' && !e.buttons)) return
  if (e.type === 'pointerdown') bar.setPointerCapture(e.pointerId)
  const r = bar.getBoundingClientRect()
  v.currentTime = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)) * v.duration
  progress.value = v.currentTime / v.duration
}

// -- each clip's details, loaded for the one on screen and the next ------------------------------
const details = reactive(new Map<string, PostDetail>())
const forms = reactive(new Map<string, FeedForm>())
const pending = new Map<string, Promise<PostDetail | null>>()

function setDetail(p: PostDetail, resetForm: boolean) {
  details.set(p.id, p)
  if (resetForm || !forms.has(p.id)) forms.set(p.id, formFrom(p))
  const i = items.value.findIndex(x => x.id === p.id)
  const it = items.value[i]
  if (it) items.value[i] = { ...it, status: p.status, status_label: p.status_label, caption: p.caption, hashtags: p.hashtags, options: p.options }
}
function detail(id: string, fresh = false): Promise<PostDetail | null> {
  if (!fresh && details.has(id)) return Promise.resolve(details.get(id)!)
  const inFlight = pending.get(id)
  if (!fresh && inFlight) return inFlight
  const req = $fetch<PostDetail>(`/api/posts/${encodeURIComponent(id)}`)
    .then((p) => {
      setDetail(p, true)
      return p
    })
    .catch(() => null)
    .finally(() => pending.delete(id))
  pending.set(id, req)
  return req
}

watch(active, (i) => {
  playActive()
  for (const it of items.value.slice(i, i + 2)) detail(it.id)
  if (list.value?.more && i >= items.value.length - 5) load(true)
})
watch(items, (now, before) => {
  if (!before?.length && now.length) {
    detail(now[0]!.id)
    if (now[1]) detail(now[1].id)
    playActive()
  }
})

// -- decisions ----------------------------------------------------------------------------------
const busy = ref<string | null>(null) // `${id}:${action}`
const stamp = ref<{ id: string, kind: 'approve' | 'reject' } | null>(null)
const DID: Record<string, string> = { unplan: 'Back to drafts', draft_now: 'Drafting a caption', save: 'Saved' }
const upper = (m: string) => m.charAt(0).toUpperCase() + m.slice(1)

async function act(it: PostItem, action: string | null, withFields = true) {
  if (!action || busy.value) return
  busy.value = `${it.id}:${action}`
  await detail(it.id)
  const f = forms.get(it.id)
  const res = await api.post<PostActionResult>(`/api/posts/${encodeURIComponent(it.id)}`, { action, ...(withFields && f ? formFields(f) : {}) })
  busy.value = null
  if (!res?.ok) return
  if (res.post) setDetail(res.post, true)
  if (action !== 'save' && action !== 'feedback') changed++
  if (action === 'approve' || action === 'reject') {
    stamp.value = { id: it.id, kind: action }
    toast.add({ title: upper(res.message || (action === 'approve' ? 'Approved' : 'Rejected')), color: action === 'approve' ? 'success' : 'neutral', icon: action === 'approve' ? 'i-lucide-check' : 'i-lucide-x', duration: 1800 })
    setTimeout(() => {
      if (stamp.value?.id === it.id) stamp.value = null
      if (current.value?.id === it.id && !sheetOpen.value) go(active.value + 1)
    }, 700)
  } else {
    api.done(res.message || DID[action] || 'Done')
  }
}
const rails = computed(() => Object.fromEntries(items.value.map(it => [it.id, decisions(details.get(it.id)?.actions, it.status)])))
const rail = (it: PostItem) => rails.value[it.id] ?? decisions(undefined, it.status)
const look = ({ icon, label, on, color }: Decision) => ({ icon, label, on, color })

// -- the sheet ----------------------------------------------------------------------------------
const sheetOpen = ref(false)
const sheetId = ref('')
const sheetTab = ref('caption')
const sheetItem = computed(() => items.value.find(i => i.id === sheetId.value) ?? null)
function openSheet(it: PostItem, tab: string) {
  sheetId.value = it.id
  sheetTab.value = tab
  sheetOpen.value = true
  detail(it.id)
}
function onSheetAct(action: string, withFields: boolean) {
  if (sheetItem.value) act(sheetItem.value, action, withFields)
}

async function share(it: PostItem) {
  const p = details.get(it.id) ?? await detail(it.id)
  if (!p) return
  if (canShareFiles) shareVideo(p.video_url, p.download_name)
  else window.open(withDownload(p.video_url), '_blank')
}

// -- filters ------------------------------------------------------------------------------------
const filterOpen = ref(false)
watch([sheetOpen, filterOpen], () => playback.reset())
const TABS = [
  { key: 'review', label: 'To review' }, { key: 'held', label: 'Held back' }, { key: 'approved', label: 'Approved' }, { key: 'auto_picked', label: 'Auto-picked' },
  { key: 'posted', label: 'Posted' }, { key: 'rejected', label: 'Rejected' }, { key: 'undrafted', label: 'No draft yet' }, { key: 'all', label: 'All' }
]
const SORTS = [
  { label: 'Best score', value: 'score' }, { label: 'Newest', value: 'new' }, { label: 'Chat spike', value: 'chat' },
  { label: 'Most chatters', value: 'chatters' }, { label: 'Model rating', value: 'rating' }, { label: 'Shortest', value: 'short' }
]
const tabLabel = computed(() => TABS.find(t => t.key === filters.status)?.label ?? filters.status)
const total = computed(() => list.value?.counts[filters.status] ?? items.value.length)
const streamerItems = computed(() => [{ label: 'All streamers', value: 'all' }, ...(list.value?.logins ?? []).map(l => ({ label: l, value: l }))])
const channel = computed({
  get: () => filters.channel || 'all',
  set: (v: string) => { filters.channel = v === 'all' ? '' : v }
})
function onlyThem(login: string) {
  filters.channel = filters.channel === login ? '' : login
  toast.add({ title: filters.channel ? `Only ${login}` : 'All streamers', icon: 'i-lucide-user', duration: 1500 })
}
watch(filters, () => {
  saveFilters(filters)
  router.replace({ query: filterQuery(filters) })
  details.clear()
  forms.clear()
  items.value = []
  active.value = 0
  scroller.value?.scrollTo({ top: 0 })
  load()
})

// first visit: say how it works, once
const hint = ref(false)
onMounted(() => {
  try {
    hint.value = !localStorage.getItem('clips.feedHint')
    localStorage.setItem('clips.feedHint', '1')
  } catch {
    hint.value = true
  }
})

// keys on a computer: J or down next, K or up previous, A approve, R reject, C caption, D details,
// space pause, M sound
useEventListener(window, 'keydown', (e: KeyboardEvent) => {
  if (e.ctrlKey || e.metaKey || e.altKey) return
  const el = e.target as HTMLElement | null
  if (el && (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName))) return
  if (el?.closest('button, a') && (e.key === ' ' || e.key === 'Enter')) return // a focused button clicks itself
  if (document.querySelector('[role="dialog"]')) return
  const it = current.value
  const keys: Record<string, () => void> = {
    arrowdown: () => go(active.value + 1), j: () => go(active.value + 1),
    arrowup: () => go(active.value - 1), k: () => go(active.value - 1),
    ' ': togglePlay, m: toggleMute,
    a: () => { if (it && !e.repeat) act(it, rail(it).yes.action) },
    r: () => { if (it && !e.repeat) act(it, rail(it).no.action) },
    c: () => { if (it) openSheet(it, 'caption') },
    d: () => { if (it) openSheet(it, 'details') }
  }
  const fn = keys[e.key.toLowerCase()]
  if (fn) {
    e.preventDefault()
    fn()
  }
})

saveFilters(filters)
load()

const STATUS_COLOR: Record<string, string> = { approved: 'bg-success', auto_picked: 'bg-success', posted: 'bg-primary', rejected: 'bg-error' }
</script>

<template>
  <div class="fixed inset-0 bg-black text-white">
    <div
      ref="scroller"
      class="no-scrollbar h-full snap-y snap-mandatory overflow-y-auto overscroll-y-contain"
      @scroll.passive="onScroll"
    >
      <section
        v-for="(it, i) in items"
        :key="it.id"
        class="relative flex h-full snap-start snap-always items-center justify-center"
      >
        <!-- the clip -->
        <div class="relative h-full w-full overflow-hidden lg:h-[calc(100%-2rem)] lg:w-auto lg:aspect-[9/16] lg:rounded-2xl lg:bg-neutral-900">
          <video
            v-if="near(i) && !it.video_deleted"
            :ref="(el) => setVideo(it.id, el)"
            :src="it.video_url"
            :poster="it.thumb_url"
            :preload="i === active ? 'auto' : 'metadata'"
            loop
            playsinline
            disablepictureinpicture
            class="size-full object-contain"
            @timeupdate="onTime($event, it.id)"
            @play="i === active && (paused = false)"
            @pause="i === active && (paused = true)"
          />
          <img v-else :src="it.thumb_url" alt="" loading="lazy" class="size-full object-contain" :class="it.video_deleted ? 'opacity-50' : ''">

          <!-- tap anywhere on the video: pause or play (space on a computer) -->
          <div
            class="absolute inset-0 select-none [-webkit-touch-callout:none]"
            aria-hidden="true"
            @pointerdown="playback.onPointerDown"
            @click.capture="playback.onClickCapture"
            @contextmenu="playback.onContextMenu"
            @click="togglePlay"
          />
          <PlaybackBoostIndicator v-if="i === active" :active="boosting" style="top: 9rem" />
          <div class="pointer-events-none absolute inset-x-0 top-0 h-28 bg-gradient-to-b from-black/60 to-transparent" />
          <div class="pointer-events-none absolute inset-x-0 bottom-0 h-64 bg-gradient-to-t from-black/85 via-black/40 to-transparent" />
          <UIcon
            v-if="i === active && paused && !it.video_deleted"
            name="i-lucide-play"
            class="pointer-events-none absolute left-1/2 top-1/2 size-16 -translate-x-1/2 -translate-y-1/2 text-white/80 drop-shadow-lg"
          />
          <p v-if="it.video_deleted" class="pointer-events-none absolute inset-x-8 top-1/2 -translate-y-1/2 text-center text-sm text-white/80">
            Video files deleted. Caption, transcript and thumbnail are kept.
          </p>

          <!-- the decision just made, for a moment before the next clip -->
          <div v-if="stamp?.id === it.id" class="pointer-events-none absolute inset-0 flex items-center justify-center">
            <span class="stamp flex size-28 items-center justify-center rounded-full shadow-2xl" :class="stamp.kind === 'approve' ? 'bg-success' : 'bg-error'">
              <UIcon :name="stamp.kind === 'approve' ? 'i-lucide-check' : 'i-lucide-x'" class="size-16 text-white" />
            </span>
          </div>

          <!-- who, when, caption: tap for the sheet -->
          <div class="absolute inset-x-0 bottom-0 pb-[calc(1.25rem+env(safe-area-inset-bottom))] pl-4 pr-20 lg:pr-4">
            <div class="mb-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm [text-shadow:0_1px_3px_rgb(0_0_0/0.9)]">
              <span class="font-bold">@{{ it.login }}</span>
              <span class="text-white/75">{{ ago(it.media_onset) }} · {{ Math.round(it.duration_s) }} s</span>
              <span
                v-if="it.status && it.status !== 'draft'"
                class="rounded px-1.5 py-0.5 text-[11px] font-bold [text-shadow:none]"
                :class="STATUS_COLOR[it.status] ?? 'bg-white/25'"
              >{{ it.status_label || it.status }}</span>
            </div>
            <button type="button" class="block w-full text-left" @click="openSheet(it, 'caption')">
              <p class="line-clamp-2 text-[15px] leading-snug [text-shadow:0_1px_3px_rgb(0_0_0/0.9)]">
                <template v-if="it.caption || it.options?.length">
                  {{ it.caption || it.options?.[0] }}
                  <span class="font-semibold">{{ (it.hashtags ?? []).join(' ') }}</span>
                </template>
                <span v-else-if="it.status === 'drafting' || it.status === 'regen'" class="text-white/75">Drafting a caption...</span>
                <span v-else class="text-white/75">No caption draft yet</span>
              </p>
              <p class="mt-1 flex flex-wrap items-center gap-x-3 text-xs text-white/75 [text-shadow:0_1px_3px_rgb(0_0_0/0.9)]">
                <span v-if="it.score != null" class="flex items-center gap-1"><UIcon name="i-lucide-trophy" class="size-3.5" />{{ it.score.toFixed(1) }}</span>
                <span v-if="it.rating" class="flex items-center gap-1"><UIcon name="i-lucide-sparkles" class="size-3.5" />{{ Math.round(it.rating) }}/10</span>
                <span v-if="it.signal" class="truncate">{{ it.signal }}</span>
              </p>
            </button>
          </div>

          <!-- progress, drag to seek -->
          <div
            v-if="i === active && !it.video_deleted"
            class="absolute inset-x-0 bottom-[env(safe-area-inset-bottom)] h-4 cursor-pointer touch-none"
            role="slider"
            aria-label="Position in the clip"
            :aria-valuenow="Math.round(progress * 100)"
            @pointerdown="seek"
            @pointermove="seek"
          >
            <div class="absolute inset-x-0 bottom-0 h-1 bg-white/25">
              <div class="h-full bg-white" :style="{ width: `${progress * 100}%` }" />
            </div>
          </div>
        </div>

        <!-- the buttons on the right -->
        <div class="absolute bottom-[calc(1.5rem+env(safe-area-inset-bottom))] right-2 flex flex-col items-center gap-3 lg:static lg:mb-8 lg:ml-4 lg:self-end">
          <button
            type="button"
            class="relative mb-1"
            :aria-label="filters.channel === it.login ? 'Show all streamers' : `Only ${it.login}`"
            @click="onlyThem(it.login)"
          >
            <UAvatar :src="avatars[it.login] || undefined" :alt="it.login" size="xl" class="ring-2 ring-white" />
            <span class="absolute -bottom-2 left-1/2 flex size-5 -translate-x-1/2 items-center justify-center rounded-full bg-primary text-white">
              <UIcon :name="filters.channel === it.login ? 'i-lucide-users' : 'i-lucide-user'" class="size-3" />
            </span>
          </button>
          <FeedRailButton
            v-bind="look(rail(it).yes)"
            :loading="busy === `${it.id}:${rail(it).yes.action}`"
            :disabled="!rail(it).yes.action"
            @click="act(it, rail(it).yes.action)"
          />
          <FeedRailButton
            v-bind="look(rail(it).no)"
            :loading="busy === `${it.id}:${rail(it).no.action}`"
            :disabled="!rail(it).no.action"
            @click="act(it, rail(it).no.action)"
          />
          <FeedRailButton icon="i-lucide-message-square-more" label="Details" @click="openSheet(it, 'caption')" />
          <FeedRailButton icon="i-lucide-message-circle" label="Chat" :count="details.get(it.id)?.chat.length" @click="openSheet(it, 'chat')" />
          <FeedRailButton
            v-if="!it.video_deleted"
            :icon="canShareFiles ? 'i-lucide-share-2' : 'i-lucide-download'"
            :label="canShareFiles ? 'Share' : 'Save'"
            :loading="!!sharing && sharing === details.get(it.id)?.video_url"
            @click="share(it)"
          />
        </div>
      </section>

      <!-- the end of the list -->
      <section v-if="items.length || error" class="flex h-full snap-start snap-always flex-col items-center justify-center gap-4 px-8 text-center">
        <template v-if="loading">
          <UIcon name="i-lucide-loader-circle" class="size-8 animate-spin text-white/70" />
          <p class="text-white/70">
            Loading more clips
          </p>
        </template>
        <template v-else-if="error">
          <UIcon name="i-lucide-circle-alert" class="size-8 text-error" />
          <p>{{ error }}</p>
          <UButton label="Try again" color="neutral" @click="load(items.length > 0)" />
        </template>
        <template v-else>
          <UIcon name="i-lucide-circle-check" class="size-10 text-success" />
          <p class="text-lg font-semibold">
            That is all {{ items.length }} in {{ tabLabel }}
          </p>
          <div class="flex flex-wrap justify-center gap-2">
            <UButton label="Back to the first" icon="i-lucide-arrow-up" color="neutral" @click="go(0)" />
            <UButton label="Other clips" icon="i-lucide-sliders-horizontal" color="neutral" variant="soft" @click="filterOpen = true" />
          </div>
        </template>
      </section>
    </div>

    <!-- nothing (yet) -->
    <div v-if="!items.length && !error" class="absolute inset-0 flex flex-col items-center justify-center gap-4 px-8 text-center">
      <template v-if="loading">
        <UIcon name="i-lucide-loader-circle" class="size-8 animate-spin text-white/70" />
      </template>
      <template v-else>
        <UIcon name="i-lucide-inbox" class="size-10 text-white/60" />
        <p class="text-lg font-semibold">
          Nothing in {{ tabLabel }}{{ filters.channel ? ` for ${filters.channel}` : '' }}
        </p>
        <UButton label="Other clips" icon="i-lucide-sliders-horizontal" color="neutral" @click="filterOpen = true" />
      </template>
    </div>

    <!-- Shared view switch and filters remain reachable on both screen sizes. -->
    <div class="pointer-events-none absolute inset-x-0 top-0 space-y-2 px-3 pt-[calc(0.5rem+env(safe-area-inset-top))] lg:px-6 lg:pt-4">
      <div class="flex items-center gap-2">
        <UButton to="/" icon="i-lucide-house" aria-label="Back to Today" color="neutral" variant="ghost" class="pointer-events-auto text-white hover:bg-white/15" />
        <PostViewSwitch current="feed" :filters="filters" inverted />
        <UButton :icon="muted ? 'i-lucide-volume-x' : 'i-lucide-volume-2'" :aria-label="muted ? 'Turn sound on' : 'Mute'" color="neutral" variant="ghost" class="pointer-events-auto ml-auto text-white hover:bg-white/15" @click="toggleMute" />
      </div>
      <div class="flex justify-center">
        <button type="button" class="pointer-events-auto flex max-w-full items-center gap-1.5 rounded-full bg-black/60 px-3.5 py-1.5 text-sm font-semibold backdrop-blur-md" @click="filterOpen = true">
          <span class="truncate">{{ tabLabel }}<span v-if="filters.channel" class="font-normal text-white/75"> - {{ filters.channel }}</span></span>
          <span v-if="items.length" class="shrink-0 font-normal text-white/75">{{ Math.min(active + 1, items.length) }}/{{ total }}</span>
          <UIcon name="i-lucide-chevron-down" class="size-4 shrink-0" />
        </button>
      </div>
      <p v-if="current && !current.video_deleted" class="text-center text-[11px] text-white/65 lg:hidden">Press and hold video for 2× speed</p>
    </div>

    <button v-if="muted && (soundBlocked || active === 0) && current && !current.video_deleted" type="button" class="absolute left-1/2 top-[calc(6.5rem+env(safe-area-inset-top))] flex -translate-x-1/2 items-center gap-2 rounded-full bg-white px-4 py-2 text-sm font-semibold text-black shadow-lg" @click="toggleMute"><UIcon name="i-lucide-volume-2" class="size-4" />Tap for sound</button>
    <p v-if="hint && items.length > 1 && active === 0" class="pointer-events-none absolute bottom-[calc(8rem+env(safe-area-inset-bottom))] left-1/2 flex -translate-x-1/2 animate-bounce items-center gap-2 whitespace-nowrap text-xs text-white/80 motion-reduce:animate-none lg:hidden"><UIcon name="i-lucide-arrow-up" class="size-4" />Swipe up for the next clip</p>

    <!-- on a computer the space left of the clip holds the keys instead -->
    <dl class="pointer-events-none absolute bottom-8 left-6 hidden grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs text-white/45 lg:grid">
      <dt class="font-semibold text-white/70">Scroll, J, K</dt><dd>next or previous clip</dd>
      <dt class="font-semibold text-white/70">A, R</dt><dd>approve, reject</dd>
      <dt class="font-semibold text-white/70">C, D</dt><dd>caption, details</dd>
      <dt class="font-semibold text-white/70">Space, M</dt><dd>pause, sound</dd>
      <dt class="font-semibold text-white/70">Hold 2</dt><dd>temporary 2× speed</dd>
    </dl>

    <FeedSheet
      v-model:open="sheetOpen"
      v-model:tab="sheetTab"
      :item="sheetItem"
      :detail="details.get(sheetId) ?? null"
      :form="forms.get(sheetId)"
      :busy="busy"
      :wide="wide"
      @act="onSheetAct"
      @refresh="detail(sheetId, true)"
    />

    <UDrawer v-model:open="filterOpen" :direction="wide ? 'right' : 'bottom'" title="Which clips" description="Choose the same clips and filters in Grid or Feed view.">
      <template #body>
        <div class="space-y-4 pb-[env(safe-area-inset-bottom)]">
          <div class="flex flex-wrap gap-1.5">
            <UButton
              v-for="t in TABS"
              :key="t.key"
              size="sm"
              :color="filters.status === t.key ? 'primary' : 'neutral'"
              :variant="filters.status === t.key ? 'solid' : 'soft'"
              @click="filters.status = t.key; filterOpen = false"
            >
              {{ t.label }}
              <span v-if="list?.counts[t.key]" class="rounded-full bg-black/20 px-1.5 text-[11px] font-bold">{{ list.counts[t.key] }}</span>
            </UButton>
          </div>
          <div class="flex gap-2">
            <USelect v-model="channel" :items="streamerItems" icon="i-lucide-user" class="min-w-0 flex-1" />
            <USelect v-model="filters.sort" :items="SORTS" icon="i-lucide-arrow-down-wide-narrow" class="min-w-0 flex-1" />
          </div>
          <div class="flex flex-wrap gap-2 border-t border-default pt-3">
            <PostViewSwitch current="feed" :filters="filters" />
            <UButton to="/" icon="i-lucide-house" label="Today" color="neutral" variant="ghost" />
          </div>
          <p class="text-xs text-muted">
            Keys on a computer: J or down for the next clip, K or up for the previous, A approve, R reject, C caption, D details, space to pause, M for sound. Hold 2 or press and hold the playing video for 2× speed.
          </p>
        </div>
      </template>
    </UDrawer>
  </div>
</template>

<style scoped>
.stamp {
  animation: stamp 700ms cubic-bezier(0.2, 0.9, 0.3, 1.3) both;
}
@keyframes stamp {
  0% { transform: scale(0.4); opacity: 0; }
  35% { transform: scale(1.1); opacity: 1; }
  70% { transform: scale(1); opacity: 1; }
  100% { transform: scale(1); opacity: 0; }
}
</style>
