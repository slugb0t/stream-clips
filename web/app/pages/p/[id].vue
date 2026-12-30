<script setup lang="ts">
import type { Platform, PostActionResult, PostDetail, StatSnap } from '~/utils/types'
import { ago, compact, composeText, dayTime, errorText, filterQuery, loginOf, withDownload } from '~/utils/text'

// One clip on the post desk: watch it, pick or write the caption, judge it, approve or reject.
// Approve, Reject and Done move on to the next clip of the list you came from.
definePageMeta({ detail: true })

const route = useRoute()
const router = useRouter()
const api = useApi()
const confirm = useConfirm()
const { copy, shareVideo, canShareFiles, sharing } = useShare()
const id = computed(() => String(route.params.id))
const filters = savedFilters()

const post = ref<PostDetail | null>(null)
const loadError = ref('')
const busy = ref<string | null>(null)

// The editor (sent with every decision, as the old page's single form did).
const caption = ref('')
const draft = ref('') // the drafted text the caption started from: editing it counts as feedback
const hashtags = ref<string[]>([])
const ticked = ref<string[]>([])
const rateNote = ref('')
const note = ref('')
const styleAll = ref(false)
const platformUrl = reactive<Record<string, string>>({})

function resetForm(p: PostDetail) {
  const options = p.options ?? []
  caption.value = p.caption || options[0] || ''
  draft.value = caption.value
  hashtags.value = [...(p.hashtags ?? [])]
  ticked.value = [...p.tags.ticked]
  rateNote.value = ''
  note.value = ''
  styleAll.value = false
}

async function load() {
  loadError.value = ''
  try {
    const p = await $fetch<PostDetail>(`/api/posts/${encodeURIComponent(id.value)}`, { query: filterQuery(filters) })
    post.value = p
    resetForm(p)
  } catch (e) {
    loadError.value = errorText(e)
  }
}
watch(id, () => {
  post.value = null
  load()
}, { immediate: true })

// Picking a drafted option fills the caption (and becomes the text edits are measured against).
// Options are keyed by position: the radio group puts the value into element ids, and caption
// text with quotes in it breaks those.
const picked = computed({
  get: () => {
    const i = (post.value?.options ?? []).indexOf(caption.value)
    return i >= 0 ? `opt-${i}` : undefined
  },
  set: (v: string | undefined) => {
    const text = v === undefined ? undefined : post.value?.options?.[Number(v.slice(4))]
    if (text !== undefined) {
      caption.value = text
      draft.value = text
    }
  }
})
const optionItems = computed(() => (post.value?.options ?? []).map((o, i) => ({ label: o, value: `opt-${i}` })))
const maxChars = computed(() => post.value?.limits.max_caption_chars ?? 150)
const preview = computed(() => composeText(caption.value, hashtags.value.join(' '), post.value?.credit ?? ''))
const can = (a: string) => !!post.value?.actions.includes(a)
const planned = computed(() => ['approved', 'auto_picked', 'posted'].includes(post.value?.status ?? ''))
const drafting = computed(() => post.value?.status === 'drafting' || post.value?.status === 'regen')

const MOVE_ON = ['approve', 'reject', 'done']
const DID: Record<string, string> = { approve: 'Approved', reject: 'Rejected', done: 'Done, video deleted' }

async function act(action: string, extra: Record<string, unknown> = {}, withFields = true) {
  if (!post.value || busy.value) return
  busy.value = action
  const fields = withFields
    ? { caption: caption.value, hashtags: hashtags.value, draft: draft.value, tag: ticked.value, rate_note: rateNote.value, note: note.value, style: styleAll.value ? '1' : '' }
    : {}
  const res = await api.post<PostActionResult>(`/api/posts/${encodeURIComponent(id.value)}`, { action, filters, ...fields, ...extra })
  busy.value = null
  if (!res?.ok) return
  api.done(res.message)
  if (MOVE_ON.includes(action)) {
    const last = id.value
    if (res.next) router.replace({ path: `/p/${encodeURIComponent(res.next)}`, query: { did: action, last } })
    else router.replace({ path: '/posts' })
    return
  }
  if (res.post) {
    post.value = res.post
    resetForm(res.post)
  }
}

async function done() {
  const ok = await confirm({ title: 'Posted it everywhere you wanted?', description: 'Done deletes the video files; caption, thumbnail and transcript stay.', confirmLabel: 'Done, delete video', color: 'primary' })
  if (ok) act('done')
}
async function publish(pl: Platform) {
  if (!pl.publish_action) return
  const ok = await confirm({ title: `Publish this clip on ${pl.label} now?`, description: 'It goes out as a Reel with the saved caption and hashtags.', confirmLabel: 'Publish', color: 'primary' })
  if (ok) act(pl.publish_action, {}, false)
}

function go(to: string | null | undefined) {
  if (to) router.replace({ path: `/p/${encodeURIComponent(to)}` })
}
const page = ref<HTMLElement | null>(null)
useClipNav(page, {
  next: () => go(post.value?.nav.next),
  prev: () => go(post.value?.nav.prev),
  keys: {
    a: () => { if (can('approve')) act('approve') },
    r: () => { if (can('reject')) act('reject') },
    s: () => { if (can('save')) act('save') }
  }
})

const banner = computed(() => {
  const did = String(route.query.did || '')
  const last = String(route.query.last || '')
  return DID[did] && last ? { label: `${DID[did]}: ${loginOf(last)} clip`, last } : null
})
const whyRows = computed(() => Object.entries(post.value?.why ?? {}))
const subtitle = computed(() => {
  const p = post.value
  if (!p) return ''
  const pos = p.nav.pos ? `${p.nav.pos} of ${p.nav.total}` : `not in the list (${p.nav.total} there)`
  return `${dayTime(p.media_onset)} · ${Math.round(p.duration_s)}s · ${pos}`
})
// How it did on each platform (analytics.py): newest numbers, history, Add numbers.
const statsOpen = ref(false)
const results = computed(() => post.value?.results ?? null)
const resultRows = computed(() => {
  const r = results.value
  if (!r) return []
  return r.platforms.filter(p => r.latest[p.key]).map(p => ({ ...p, s: r.latest[p.key]! }))
})
function onStats(p: PostDetail) {
  post.value = p // numbers only: the caption editor keeps what is typed
}

// From the Results page's "Add how it did" list: open the numbers drawer right away.
watch(() => post.value?.results, (r) => {
  if (r && route.query.stats === '1') {
    statsOpen.value = true
    router.replace({ query: { ...route.query, stats: undefined } })
  }
})
async function deleteSnap(s: StatSnap) {
  const label = results.value?.platforms.find(p => p.key === s.platform)?.label ?? s.platform
  const ok = await confirm({ title: `Delete these ${label} numbers?`, description: `${compact(s.views)} views, entered ${ago(s.t)}.`, confirmLabel: 'Delete', color: 'error' })
  if (!ok) return
  const res = await api.post<PostActionResult>(`/api/posts/${encodeURIComponent(id.value)}/stats`, { action: 'delete', id: s.id })
  if (res?.ok && res.post) {
    api.done(res.message)
    onStats(res.post)
  }
}
function engage(s: StatSnap) {
  return `${(100 * s.engagement).toFixed(1)}% engaged`
}

// Edited on the site (the editor page): the video above is the edited one.
const editNote = computed(() => {
  const e = post.value?.edit
  if (!e) return ''
  if (['queued', 'rendering'].includes(e.state ?? '')) return 'An edit is rendering; refresh in a moment.'
  if (['undo', 'undoing'].includes(e.state ?? '')) return 'Going back to the original; refresh in a moment.'
  const was = e.duration_s ? `Edited: ${e.duration_s.toFixed(1)} s (was ${e.original_s.toFixed(1)} s)` : ''
  if (e.state === 'failed') return `The last edit did not render: ${e.error ?? 'error'}${was ? `. ${was}` : ''}`
  return was
})

const statusColor = computed(() => {
  const s = post.value?.status
  return s === 'approved' || s === 'auto_picked' ? 'success' : s === 'posted' ? 'primary' : s === 'rejected' ? 'error' : 'neutral'
})
</script>

<template>
  <div ref="page" class="pb-[calc(5rem+env(safe-area-inset-bottom))]">
    <PageHeader :title="post?.login || loginOf(id)" :subtitle="subtitle" back="/posts">
      <template #right>
        <UButton icon="i-lucide-chevron-left" color="neutral" variant="ghost" square :disabled="!post?.nav.prev" aria-label="Previous clip" @click="go(post?.nav.prev)" />
        <UButton icon="i-lucide-chevron-right" color="neutral" variant="ghost" square :disabled="!post?.nav.next" aria-label="Next clip" @click="go(post?.nav.next)" />
      </template>
    </PageHeader>

    <PageBody>
      <UAlert
        v-if="banner"
        color="success"
        variant="subtle"
        icon="i-lucide-circle-check"
        :title="banner.label"
        :actions="[{ label: 'Open to change', to: `/p/${encodeURIComponent(banner.last)}`, color: 'success', variant: 'outline' }]"
        close
        @update:open="router.replace({ query: {} })"
      />
      <LoadError v-if="loadError" :message="loadError" @retry="load()" />

      <div v-if="post" class="grid grid-cols-1 gap-6 lg:grid-cols-[minmax(0,420px)_minmax(0,1fr)]">
        <!-- the clip -->
        <div class="space-y-3 lg:sticky lg:top-20 lg:self-start">
          <template v-if="!post.video_deleted">
            <ClipVideo :src="post.video_url" :poster="post.thumb_url" />
            <div class="flex flex-wrap justify-center gap-2">
              <UButton v-if="canShareFiles" icon="i-lucide-share-2" :label="sharing ? 'Preparing...' : 'Share video'" :loading="!!sharing" color="neutral" variant="soft" size="sm" @click="shareVideo(post.video_url, post.download_name)" />
              <UButton :to="withDownload(post.video_url)" external icon="i-lucide-download" label="Download" color="neutral" variant="soft" size="sm" />
              <UButton :to="withDownload(post.clean_url)" external icon="i-lucide-captions-off" label="No captions" color="neutral" variant="soft" size="sm" />
              <UButton v-if="post.can_edit" :to="`/edit/${encodeURIComponent(post.id)}`" icon="i-lucide-scissors" label="Edit video" color="neutral" variant="soft" size="sm" />
              <UButton :to="`/c/${encodeURIComponent(post.id)}`" icon="i-lucide-clipboard-check" label="Clip review" color="neutral" variant="ghost" size="sm" />
            </div>
            <p v-if="editNote" class="text-center text-xs" :class="post.edit?.state === 'failed' ? 'text-error' : 'text-muted'">
              {{ editNote }}
            </p>
          </template>
          <div v-else class="space-y-2 text-center">
            <img :src="post.thumb_url" alt="" class="mx-auto w-48 rounded-xl opacity-70">
            <p class="text-sm text-muted">
              Video files deleted {{ ago(post.purged_at) }} because {{ post.purge_label }}. Captions, transcript and thumbnail are kept.
            </p>
          </div>
        </div>

        <!-- the post -->
        <div class="min-w-0 space-y-5">
          <div class="flex flex-wrap items-center gap-2 text-sm">
            <UBadge :label="post.status_label || 'no draft'" :color="statusColor" variant="subtle" size="lg" />
            <UBadge v-if="post.safety && post.safety.verdict !== 'clear'" :label="post.safety.label" :title="post.safety.what" color="error" variant="subtle" size="lg" icon="i-lucide-shield-alert" />
            <UBadge v-if="post.held" label="held back" color="neutral" variant="outline" size="lg" icon="i-lucide-archive" />
            <span v-if="post.plan_day && planned" class="text-muted">for {{ post.plan_day }} {{ post.slot || '' }}</span>
            <span v-if="post.status" class="text-xs text-dimmed">{{ post.status_by_label }}, {{ ago(post.status_at) }}</span>
          </div>
          <UAlert v-if="post.error" color="error" variant="subtle" icon="i-lucide-circle-alert" :description="post.error" />

          <div v-if="!post.status" class="rounded-xl border border-dashed border-default p-4 text-sm text-muted">
            No caption draft yet. Drafts are made automatically for clips from the last {{ post.lookback_h }} hours, newest first.
          </div>
          <div v-else-if="drafting" class="flex items-center gap-3 rounded-xl border border-default bg-elevated/40 p-4 text-sm">
            <UIcon name="i-lucide-loader-circle" class="size-5 animate-spin text-primary" />
            <span class="flex-1">The caption model is drafting this one.</span>
            <UButton label="Refresh" color="neutral" variant="soft" size="sm" @click="load()" />
          </div>

          <template v-else>
            <section v-if="optionItems.length">
              <SectionTitle title="Caption options" icon="i-lucide-sparkles" />
              <URadioGroup v-model="picked" :items="optionItems" variant="card" :ui="{ fieldset: 'gap-2', item: 'p-3', label: 'font-normal' }" />
            </section>

            <section class="space-y-3">
              <UFormField label="Caption" :hint="`${caption.length}/${maxChars}`" :ui="{ hint: caption.length > maxChars ? 'text-error' : 'text-muted' }">
                <UTextarea v-model="caption" autoresize :rows="2" :maxrows="8" class="w-full" />
              </UFormField>
              <UFormField label="Hashtags" :hint="`at most ${post.limits.max_tags}`">
                <UInputTags v-model="hashtags" placeholder="#hashtag" :max-length="40" class="w-full" />
              </UFormField>
              <UFormField label="Post text">
                <div class="relative rounded-lg border border-default bg-elevated/50 p-3 pr-12 text-sm whitespace-pre-wrap">
                  {{ preview }}
                  <UButton icon="i-lucide-copy" color="neutral" variant="ghost" size="sm" square class="absolute right-1.5 top-1.5" aria-label="Copy text" @click="copy(preview)" />
                </div>
              </UFormField>
            </section>
          </template>

          <section v-if="post.status !== 'drafting' && post.status !== 'regen'">
            <SectionTitle title="What is good or bad about it?" icon="i-lucide-thumbs-up" />
            <p v-if="post.tags.last" class="mb-2 text-xs text-muted">
              Last feedback: {{ post.tags.last.badge }}<span v-if="post.tags.last.text">, {{ post.tags.last.text }}</span>
              ({{ ago(post.tags.last.t) }}, on {{ post.tags.last.page === 'posts' ? 'Posts' : 'Pilot review' }})
            </p>
            <p class="mb-3 text-xs text-muted">
              Optional. Saved with your decision below; it teaches the picker what you like.
            </p>
            <TagChips v-model="ticked" :good="post.tags.good" :bad="post.tags.bad" />
            <UInput v-model="rateNote" placeholder="Why, in your words (optional)" class="mt-3 w-full" />
          </section>

          <div class="space-y-2">
            <FoldSection v-if="planned" title="Posting" icon="i-lucide-send" default-open>
              <div class="space-y-3">
                <div v-for="pl in post.posting" :key="pl.key" class="space-y-2">
                  <p class="font-medium">
                    {{ pl.label }}
                  </p>
                  <p v-if="pl.state === 'done'" class="text-muted">
                    Posted{{ pl.auto ? ' automatically' : '' }} {{ ago(pl.at) }}
                    <ULink v-if="pl.url" :to="pl.url" target="_blank" class="text-primary">link</ULink>
                  </p>
                  <p v-else-if="pl.state === 'queued' || pl.state === 'publishing'" class="text-muted">
                    {{ pl.state }}, refresh in a minute
                  </p>
                  <template v-else>
                    <UAlert v-if="pl.state === 'failed'" color="error" variant="subtle" :description="`Last try failed: ${pl.error}`" />
                    <UButton
                      v-if="pl.publish_action"
                      :label="pl.state === 'failed' ? 'Try again' : `Publish to ${pl.label} now`"
                      icon="i-lucide-send"
                      :loading="busy === pl.publish_action"
                      @click="publish(pl)"
                    />
                    <div class="flex gap-2">
                      <UInput v-model="platformUrl[pl.key]" type="url" :placeholder="`${pl.label} link (optional)`" class="min-w-0 flex-1" />
                      <UButton
                        :label="`Posted on ${pl.label}`"
                        color="neutral"
                        variant="soft"
                        :loading="busy === 'posted'"
                        @click="act('posted', { platform: pl.key, url: platformUrl[pl.key] || '' }, false)"
                      />
                    </div>
                  </template>
                </div>
                <p v-if="post.done" class="text-success">
                  Done {{ ago(post.done_at) }}.
                </p>
              </div>
            </FoldSection>

            <FoldSection v-if="results" title="How it did" icon="i-lucide-chart-no-axes-column" :default-open="post.status === 'posted'" :count="results.history.length">
              <div class="space-y-3">
                <UAlert
                  v-if="results.due"
                  color="primary"
                  variant="subtle"
                  icon="i-lucide-bell"
                  title="Time to add how it did"
                  description="Its numbers have settled. They steer what gets clipped and how it is captioned."
                />
                <div v-for="r in resultRows" :key="r.key" class="space-y-1">
                  <div class="flex items-baseline gap-2">
                    <span class="font-medium">{{ r.label }}</span>
                    <span class="font-display text-lg font-extrabold">{{ compact(r.s.views) }}</span>
                    <span class="text-muted">views</span>
                    <UBadge v-if="!r.s.counted" label="Early" color="neutral" variant="subtle" size="sm" />
                  </div>
                  <p class="text-xs text-muted">
                    {{ compact(r.s.likes) }} likes · {{ compact(r.s.comments) }} comments · {{ compact(r.s.shares) }} shares
                    <template v-if="r.s.reposts !== null">
                      · {{ compact(r.s.reposts) }} reposts
                    </template>
                    <template v-if="r.s.saves !== null">
                      · {{ compact(r.s.saves) }} saves
                    </template>
                    · {{ engage(r.s) }} · {{ Math.round(r.s.age_h / 24 * 10) / 10 }} d after posting
                  </p>
                </div>
                <p v-if="!resultRows.length" class="text-muted">
                  No numbers yet. Add them a few days after posting; they count once 2 days have passed.
                </p>
                <UButton label="Add numbers" icon="i-lucide-plus" color="primary" variant="soft" @click="statsOpen = true" />
                <details v-if="results.history.length" class="text-xs">
                  <summary class="cursor-pointer text-muted">
                    Every entry ({{ results.history.length }})
                  </summary>
                  <ul class="mt-2 space-y-1">
                    <li v-for="h in results.history" :key="h.id" class="flex items-center gap-2">
                      <span class="min-w-0 flex-1 truncate">
                        {{ results.platforms.find(p => p.key === h.platform)?.label ?? h.platform }}: {{ compact(h.views) }} views, {{ ago(h.t) }}{{ h.source === 'screenshot' ? ', from a screenshot' : '' }}
                      </span>
                      <UButton icon="i-lucide-trash-2" size="xs" color="neutral" variant="ghost" aria-label="Delete this entry" @click="deleteSnap(h)" />
                    </li>
                  </ul>
                </details>
              </div>
            </FoldSection>

            <FoldSection title="Why this clip" icon="i-lucide-info" :default-open="!planned">
              <dl class="space-y-2">
                <div v-for="[k, v] in whyRows" :key="k">
                  <dt class="text-xs font-semibold text-muted">
                    {{ k }}
                  </dt>
                  <dd class="break-words">
                    <ULink v-if="v.startsWith('http')" :to="v" target="_blank" class="text-primary">
                      {{ v }}
                    </ULink>
                    <template v-else>
                      {{ v }}
                    </template>
                  </dd>
                </div>
              </dl>
            </FoldSection>

            <FoldSection v-if="post.status && !drafting" title="Feedback or new options" icon="i-lucide-wand-sparkles">
              <div class="space-y-3">
                <UTextarea v-model="note" autoresize :rows="2" placeholder="e.g. funnier, less cringe, mention the car, never use &quot;bro&quot;" class="w-full" />
                <UCheckbox v-model="styleAll" label="Apply to all future captions" />
                <div class="flex flex-wrap gap-2">
                  <UButton label="New options with this note" icon="i-lucide-refresh-cw" :loading="busy === 'regen'" @click="act('regen')" />
                  <UButton label="Just save the note" color="neutral" variant="soft" :disabled="!note.trim()" :loading="busy === 'feedback'" @click="act('feedback')" />
                </div>
              </div>
            </FoldSection>

            <FoldSection title="Chat around the spike" icon="i-lucide-message-square" :count="post.chat.length">
              <ChatLog :lines="post.chat" />
            </FoldSection>

            <FoldSection title="Transcript" icon="i-lucide-scroll-text">
              <p class="mb-2">
                <span class="font-semibold">Streamer (captions):</span> {{ post.caption_text || 'none' }}
              </p>
              <p><span class="font-semibold">Everything heard:</span> {{ post.transcript || 'none' }}</p>
            </FoldSection>

            <FoldSection v-if="post.history.length" title="Feedback on this clip" icon="i-lucide-history" :count="post.history.length">
              <ul class="space-y-1">
                <li v-for="(h, i) in post.history" :key="i">
                  <span class="text-dimmed">{{ ago(h.t) }}</span> {{ h.text }}
                </li>
              </ul>
            </FoldSection>
          </div>
        </div>
      </div>
      <div v-else-if="!loadError" class="grid grid-cols-1 gap-6 lg:grid-cols-[420px_1fr]">
        <USkeleton class="mx-auto aspect-[9/16] h-[62dvh] max-w-full rounded-2xl" />
        <div class="space-y-3">
          <USkeleton class="h-6 w-40" />
          <USkeleton v-for="i in 3" :key="i" class="h-14 rounded-xl" />
        </div>
      </div>
    </PageBody>

    <StatsDrawer v-if="post && results" v-model:open="statsOpen" :clip-id="id" :results="results" @update="onStats" />

    <!-- decisions, always in reach of a thumb -->
    <ActionBar v-if="post">
      <template v-if="drafting">
        <UButton label="Refresh" icon="i-lucide-refresh-cw" color="neutral" variant="soft" size="lg" block @click="load()" />
      </template>
      <template v-else>
        <UButton v-if="can('draft_now')" label="Draft now" icon="i-lucide-sparkles" size="lg" :loading="busy === 'draft_now'" @click="act('draft_now', {}, false)" />
        <UButton v-if="can('reject')" label="Reject" icon="i-lucide-x" color="error" variant="soft" size="lg" :loading="busy === 'reject'" @click="act('reject')" />
        <UButton v-if="can('unplan')" label="To drafts" icon="i-lucide-undo-2" color="neutral" variant="soft" size="lg" :loading="busy === 'unplan'" @click="act('unplan')" />
        <UButton v-if="can('save')" label="Save" icon="i-lucide-save" color="neutral" variant="outline" size="lg" :loading="busy === 'save'" @click="act('save')" />
        <UButton v-if="can('approve')" label="Approve" icon="i-lucide-check" color="success" size="lg" :loading="busy === 'approve'" @click="act('approve')" />
        <UButton v-if="can('done')" label="Done" icon="i-lucide-circle-check" size="lg" :loading="busy === 'done'" @click="done" />
      </template>
    </ActionBar>
  </div>
</template>
