<script setup lang="ts">
import { usePlaybackBoost } from '~/composables/usePlaybackBoost'
import type { ClipEdit, ClipEditResult, ClipTimeline } from '~/utils/types'
import type { Part } from '~/utils/edit'
import { clock, deletePart, isKept, keptLength, merged, moveEdge, partAt, restoreGap, sameParts, skipTo, splitAt, toEdited, toSource } from '~/utils/edit'
import { errorText } from '~/utils/text'

// The clip editor: a timeline like CapCut's or iMovie's. Drag the yellow ends to trim, split at
// the playhead and select a part to delete it, fix caption words and switch the layout. Saving
// renders the edit on the server (editor.py); the clip's video then is the edited one, so Share,
// Download, Instagram and Facebook all use it. Every edit starts from the clip as it was first
// rendered, so changing or undoing one loses nothing.
definePageMeta({ detail: true })

const route = useRoute()
const router = useRouter()
const api = useApi()
const confirm = useConfirm()
const toast = useToast()
const id = computed(() => String(route.params.id))

const ed = ref<ClipEdit | null>(null)
const loadError = ref('')
const parts = ref<Part[]>([])
const texts = reactive<Record<string, string>>({})
const layoutKey = ref('')
const saved = ref('')
const tab = ref('captions')
const busy = ref<string | null>(null)
const strip = ref<ClipTimeline | null>(null)
const sel = ref<number | null>(null) // the selected part
const gapSel = ref<number | null>(null) // the cut-out mark tapped: after parts[i]

const vid = ref<HTMLVideoElement | null>(null)
const playback = usePlaybackBoost(vid)
const { boosting } = playback
const timeline = ref<{ zoomBy: (f: number) => void } | null>(null)
const now = ref(0)
const playing = ref(false)

// Phones and tablets get the fixed middle playhead; a mouse gets a line to drag.
const coarse = ref(false)
let mq: MediaQueryList | null = null
const onMq = () => {
  coarse.value = !!mq?.matches
}
onMounted(() => {
  mq = window.matchMedia('(pointer: coarse)')
  onMq()
  mq.addEventListener('change', onMq)
})
onBeforeUnmount(() => mq?.removeEventListener('change', onMq))

const PENDING = ['queued', 'rendering', 'undo', 'undoing']
const pending = computed(() => PENDING.includes(ed.value?.state ?? ''))
const dur = computed(() => ed.value?.duration ?? 0)
const lines = computed(() => ed.value?.lines ?? [])
const minLen = computed(() => ed.value?.min_len ?? 3)
const locked = computed(() => pending.value || !!ed.value?.blocked)

function snapshot(): string {
  return JSON.stringify({ p: merged(parts.value).map(([a, b]) => [+a.toFixed(2), +b.toFixed(2)]), t: changedTexts(), l: layoutKey.value })
}
function changedTexts(): Record<string, string> {
  const out: Record<string, string> = {}
  for (const l of lines.value) {
    const t = (texts[String(l.i)] ?? l.original).trim().replace(/\s+/g, ' ')
    if (t !== l.original) out[String(l.i)] = t
  }
  return out
}
const dirty = computed(() => !!ed.value && snapshot() !== saved.value)

// -- undo and redo inside this page ------------------------------------------------------------
const past = ref<Part[][]>([])
const future = ref<Part[][]>([])
const copy = (p: Part[]) => p.map(x => [x[0], x[1]] as Part)
function remember() {
  past.value.push(copy(parts.value))
  if (past.value.length > 100) past.value.shift()
  future.value = []
}
function change(next: Part[]) {
  if (sameParts(next, parts.value)) return
  remember()
  parts.value = next
}
function undo() {
  const p = past.value.pop()
  if (!p) return
  future.value.push(copy(parts.value))
  parts.value = p
  sel.value = null
  gapSel.value = null
}
function redo() {
  const p = future.value.pop()
  if (!p) return
  past.value.push(copy(parts.value))
  parts.value = p
  sel.value = null
  gapSel.value = null
}

function fill(e: ClipEdit) {
  ed.value = e
  parts.value = e.edit.segments.map(p => [p[0], p[1]] as Part)
  for (const k of Object.keys(texts)) delete texts[k]
  for (const l of e.lines ?? []) texts[String(l.i)] = l.text
  layoutKey.value = e.edit.layout ?? e.layout_now?.key ?? ''
  sel.value = null
  gapSel.value = null
  past.value = []
  future.value = []
  saved.value = snapshot()
  seek(parts.value[0]?.[0] ?? 0)
}

let poll: ReturnType<typeof setTimeout> | null = null
function stopPoll() {
  if (poll) clearTimeout(poll)
  poll = null
}
async function loadStrip() {
  try {
    strip.value = await $fetch<ClipTimeline>(`/api/edit/${encodeURIComponent(id.value)}/timeline`)
  } catch {
    strip.value = null // the timeline works without thumbnails
  }
}
async function load(after?: 'save' | 'undo') {
  loadError.value = ''
  try {
    const e = await $fetch<ClipEdit>(`/api/edit/${encodeURIComponent(id.value)}`)
    if (PENDING.includes(e.state ?? '')) {
      ed.value = e
      stopPoll()
      poll = setTimeout(() => load(after), 3000)
      return
    }
    stopPoll()
    if (after && e.state === 'failed') {
      fill(e)
      toast.add({ title: 'The edit did not render', description: e.error ?? '', color: 'error', icon: 'i-lucide-circle-alert' })
      return
    }
    if (after) {
      api.done(after === 'undo' ? 'back to the original clip' : `edited: the clip is now ${(e.edited_dur ?? 0).toFixed(1)} s`)
      router.replace(e.page)
      return
    }
    fill(e)
    if (e.base_url && !strip.value) loadStrip()
  } catch (err) {
    loadError.value = errorText(err)
  }
}
watch(id, () => {
  ed.value = null
  strip.value = null
  load()
}, { immediate: true })
onBeforeUnmount(stopPoll)

// -- playback: removed parts are skipped, so it plays as the edit will -------------------------
const kept = computed(() => keptLength(parts.value))
const nowE = computed(() => toEdited(parts.value, now.value))

/** Move the playhead; a moment that was cut out moves to where the next part starts. */
function seek(t: number) {
  let at = Math.min(Math.max(t, 0), Math.max(0, dur.value - 0.05))
  if (parts.value.length && !isKept(parts.value, at)) at = toSource(parts.value, toEdited(parts.value, at))
  now.value = at
  const v = vid.value
  if (v && Math.abs(v.currentTime - at) > 0.001) v.currentTime = at
}
function seekE(e: number) {
  seek(toSource(parts.value, Math.min(Math.max(e, 0), Math.max(0, kept.value - 0.02))))
}
function toggle() {
  const v = vid.value
  if (!v) return
  if (v.paused) {
    if (skipTo(parts.value, v.currentTime) === 'end' || nowE.value >= kept.value - 0.05) seek(parts.value[0]?.[0] ?? 0)
    v.play().catch(() => {})
  } else {
    v.pause()
  }
}
function onScrub(on: boolean) {
  if (on) vid.value?.pause()
}
let raf = 0
function tick() {
  const v = vid.value
  if (v && !v.paused) {
    const to = skipTo(parts.value, v.currentTime)
    if (to === 'end') {
      v.pause()
      seek(parts.value[0]?.[0] ?? 0)
    } else if (to !== null) {
      v.currentTime = to
      now.value = to
    } else {
      now.value = v.currentTime
    }
  }
  raf = requestAnimationFrame(tick)
}
onMounted(() => {
  raf = requestAnimationFrame(tick)
})
onBeforeUnmount(() => cancelAnimationFrame(raf))
// A part taken out under the playhead: move it to what is left.
watch(parts, () => {
  if (parts.value.length && !isKept(parts.value, now.value)) seek(now.value)
  if (sel.value !== null && sel.value >= parts.value.length) sel.value = null
  if (gapSel.value !== null && gapSel.value >= parts.value.length - 1) gapSel.value = null
})

// -- the edit -----------------------------------------------------------------------------
const tooMany = computed(() => parts.value.length >= (ed.value?.max_segments ?? 12))
const tooShort = computed(() => kept.value < minLen.value)
const sizeMb = computed(() => {
  const e = ed.value
  if (!e?.mb_per_s) return null
  const mb = e.mb_per_s * kept.value
  return e.max_mb ? Math.min(mb, e.max_mb) : mb
})
const selPart = computed(() => (sel.value !== null ? parts.value[sel.value] ?? null : null))
const gapLen = computed(() => {
  const i = gapSel.value
  if (i === null || !parts.value[i + 1]) return 0
  return parts.value[i + 1]![0] - parts.value[i]![1]
})

function split() {
  if (locked.value) return
  if (tooMany.value) {
    toast.add({ title: `At most ${ed.value?.max_segments ?? 12} parts`, color: 'warning', icon: 'i-lucide-triangle-alert' })
    return
  }
  vid.value?.pause()
  const next = splitAt(parts.value, now.value)
  if (!next) {
    toast.add({ title: 'Move the playhead a bit away from the edge of a part first', color: 'neutral', icon: 'i-lucide-info' })
    return
  }
  change(next)
  sel.value = null
  gapSel.value = null
}
function deleteSelected() {
  const i = sel.value
  if (locked.value || i === null) return
  if (parts.value.length < 2) {
    toast.add({ title: 'This is the whole clip: drag the yellow ends to trim it', color: 'neutral', icon: 'i-lucide-info' })
    return
  }
  const next = deletePart(parts.value, i)
  if (keptLength(next) < minLen.value) {
    toast.add({ title: `The clip has to stay at least ${minLen.value} s long`, color: 'warning', icon: 'i-lucide-triangle-alert' })
    return
  }
  change(next)
  sel.value = null
}
function putBack() {
  const i = gapSel.value
  if (locked.value || i === null) return
  change(restoreGap(parts.value, i))
  gapSel.value = null
}
/** Q and W: trim the part under the playhead up to the playhead (start or end). */
function trimToPlayhead(edge: 'start' | 'end') {
  const k = partAt(parts.value, now.value)
  if (locked.value || k < 0) return
  change(moveEdge(parts.value, k, edge, now.value, dur.value, minLen.value))
}
function onSelect(i: number | null) {
  sel.value = i
  gapSel.value = null
}
function onGap(i: number) {
  gapSel.value = gapSel.value === i ? null : i
  sel.value = null
}
function onParts(next: Part[]) {
  parts.value = next
}

const layoutItems = computed(() => (ed.value?.layouts ?? []).map(l => ({
  label: l.label,
  value: l.key,
  disabled: !l.ok,
  description: !l.ok ? l.why : l.key === ed.value?.layout_now?.key ? 'As the clip was rendered' : 'Renders the clip again from the stream, about a minute'
})))
const layoutLabel = computed(() => ed.value?.layouts?.find(l => l.key === layoutKey.value)?.label ?? '')
const previewOther = computed(() => !!ed.value?.base_layout && layoutKey.value !== ed.value.base_layout)

const subtitle = computed(() => {
  const e = ed.value
  if (!e) return ''
  const size = sizeMb.value ? ` · about ${Math.round(sizeMb.value)} MB` : ''
  return `${e.login} · ${kept.value.toFixed(1)} s of ${e.duration.toFixed(1)} s${size}`
})
const canSave = computed(() => !!ed.value && dirty.value && !pending.value && !ed.value.blocked && !tooShort.value && !busy.value)
const canRestore = computed(() => !!ed.value && !pending.value && !ed.value.blocked && (ed.value.edited_dur !== null || ed.value.state === 'failed'))

async function save() {
  const e = ed.value
  if (!e || !canSave.value) return
  const segs = merged(parts.value)
  if (segs.length > (e.max_segments ?? 12)) {
    toast.add({ title: `At most ${e.max_segments} parts`, color: 'warning', icon: 'i-lucide-triangle-alert' })
    return
  }
  const lay = layoutKey.value !== (e.edit.layout ?? e.layout_now?.key) ? ` in the ${layoutLabel.value} layout` : ''
  const ok = await confirm({
    title: 'Save this edit?',
    description: `The clip becomes ${kept.value.toFixed(1)} s${lay}. Share, Download, Instagram and Facebook then use the edited video. You can go back to the original later.`,
    confirmLabel: 'Save edit',
    color: 'primary'
  })
  if (!ok) return
  vid.value?.pause()
  busy.value = 'save'
  const res = await api.post<ClipEditResult>(`/api/edit/${encodeURIComponent(id.value)}`, {
    action: 'save', segments: segs, texts: changedTexts(), layout: layoutKey.value || null
  })
  busy.value = null
  if (!res?.ok) return
  toast.add({ title: res.message.charAt(0).toUpperCase() + res.message.slice(1), color: 'info', icon: 'i-lucide-loader-circle' })
  if (res.edit) ed.value = res.edit
  load('save')
}
async function restoreOriginal() {
  if (!canRestore.value) return
  const ok = await confirm({ title: 'Go back to the original clip?', description: 'The saved edit is removed and the clip is as it was first rendered.', confirmLabel: 'Restore original', color: 'error' })
  if (!ok) return
  busy.value = 'undo'
  const res = await api.post<ClipEditResult>(`/api/edit/${encodeURIComponent(id.value)}`, { action: 'undo' })
  busy.value = null
  if (!res?.ok) return
  if (res.edit) ed.value = res.edit
  load('undo')
}
function reset() {
  if (ed.value) fill(ed.value)
}

// Keys, as in most editors: Space plays, arrows step (Shift: 1 s), S or Ctrl+B splits, Delete
// removes the selected part, Q and W trim to the playhead, Ctrl+Z and Ctrl+Shift+Z undo and redo,
// + and - zoom, Esc lets go of the selection.
function onKey(ev: KeyboardEvent) {
  const el = ev.target as HTMLElement | null
  if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.isContentEditable)) return
  if (!ed.value || ev.altKey) return
  const k = ev.key.toLowerCase()
  const mod = ev.ctrlKey || ev.metaKey
  if (mod && k === 'z') {
    if (ev.shiftKey) redo()
    else undo()
  } else if (mod && k === 'y') {
    redo()
  } else if (mod && k === 'b') {
    split()
  } else if (mod) {
    return
  } else if (k === ' ') {
    toggle()
  } else if (k === 's') {
    split()
  } else if (k === 'delete' || k === 'backspace') {
    if (sel.value === null) return
    deleteSelected()
  } else if (k === 'q') {
    trimToPlayhead('start')
  } else if (k === 'w') {
    trimToPlayhead('end')
  } else if (k === 'arrowleft' || k === 'arrowright') {
    vid.value?.pause()
    seekE(nowE.value + (k === 'arrowleft' ? -1 : 1) * (ev.shiftKey ? 1 : 0.1))
  } else if (k === '+' || k === '=') {
    timeline.value?.zoomBy(1.5)
  } else if (k === '-') {
    timeline.value?.zoomBy(1 / 1.5)
  } else if (k === 'escape') {
    sel.value = null
    gapSel.value = null
  } else {
    return
  }
  ev.preventDefault()
}
onMounted(() => window.addEventListener('keydown', onKey))
onBeforeUnmount(() => window.removeEventListener('keydown', onKey))

const TABS = [
  { label: 'Captions', value: 'captions', icon: 'i-lucide-captions' },
  { label: 'Layout', value: 'layout', icon: 'i-lucide-layout-panel-top' }
]
const TOOL = 'size-11 justify-center'
</script>

<template>
  <div class="pb-24">
    <PageHeader title="Edit clip" :subtitle="subtitle" :back="ed?.page ?? '/posts'" />

    <PageBody>
      <LoadError v-if="loadError" :message="loadError" @retry="load()" />
      <div v-if="!ed && !loadError" class="space-y-3">
        <USkeleton class="mx-auto aspect-[9/16] h-[40dvh] rounded-2xl" />
        <USkeleton class="h-24 w-full rounded-lg" />
      </div>

      <template v-if="ed">
        <UAlert v-if="pending" color="info" variant="subtle" icon="i-lucide-loader-circle" :ui="{ icon: 'animate-spin' }"
                :title="ed.state === 'undo' || ed.state === 'undoing' ? 'Going back to the original clip' : 'Rendering the edit'"
                description="This page updates by itself and goes back to the clip when it is done." />
        <UAlert v-else-if="ed.blocked" color="warning" variant="subtle" icon="i-lucide-lock" title="Cannot edit right now" :description="ed.blocked" />
        <UAlert v-if="ed.state === 'failed' && !pending" color="error" variant="subtle" icon="i-lucide-circle-alert" title="The last edit did not render"
                :description="ed.error ?? ''" />
        <UAlert v-if="ed.posted_on?.length" color="neutral" variant="subtle" icon="i-lucide-info"
                :description="`Already on ${ed.posted_on.join(' and ')}: that post keeps its video. Share, Download and new posts use the edit.`" />

        <div v-if="ed.base_url" class="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,340px)_minmax(0,1fr)] lg:gap-6">
          <!-- the player -->
          <div class="min-w-0 lg:sticky lg:top-20 lg:self-start">
            <div class="relative mx-auto aspect-[9/16] h-[40dvh] max-h-[640px] max-w-full lg:h-[62dvh]">
              <video
                ref="vid"
                :src="ed.base_url"
                playsinline
                preload="auto"
                class="size-full select-none rounded-2xl bg-black object-contain shadow-lg shadow-black/40 [-webkit-touch-callout:none]"
                @click="toggle"
                @pointerdown="playback.onPointerDown"
                @click.capture="playback.onClickCapture"
                @contextmenu="playback.onContextMenu"
                @play="playing = true"
                @pause="playing = false"
                @loadedmetadata="seek(now)"
              />
              <PlaybackBoostIndicator :active="boosting" />
              <div v-if="previewOther" class="pointer-events-none absolute inset-x-2 bottom-2 rounded-md bg-black/70 px-2 py-1 text-center text-xs text-white">
                The preview shows the current layout. Saving renders it as {{ layoutLabel }}.
              </div>
            </div>
            <p class="mt-2 text-center text-xs text-muted">Hold <kbd class="font-semibold">2</kbd> or press and hold video for 2× speed.</p>
          </div>

          <!-- the timeline and the rest of the edit -->
          <div class="min-w-0 space-y-3">
            <div class="flex items-center gap-1">
              <UButton :icon="playing ? 'i-lucide-pause' : 'i-lucide-play'" :aria-label="playing ? 'Pause' : 'Play'" color="neutral" variant="soft" size="lg" :class="TOOL" @click="toggle" />
              <span class="ml-1 font-mono text-sm tabular-nums">{{ clock(nowE) }} <span class="text-dimmed">/ {{ clock(kept) }}</span></span>
              <div class="ml-auto flex gap-1">
                <UButton icon="i-lucide-undo-2" aria-label="Undo" color="neutral" variant="ghost" size="lg" :class="TOOL" :disabled="!past.length || locked" @click="undo" />
                <UButton icon="i-lucide-redo-2" aria-label="Redo" color="neutral" variant="ghost" size="lg" :class="TOOL" :disabled="!future.length || locked" @click="redo" />
              </div>
            </div>

            <EditTimeline
              ref="timeline"
              :parts="parts"
              :dur="dur"
              :now="now"
              :sel="sel"
              :strip="strip"
              :coarse="coarse"
              :min-len="minLen"
              :disabled="locked"
              @update:parts="onParts"
              @edit-start="remember"
              @seek="seek"
              @scrub="onScrub"
              @select="onSelect"
              @gap="onGap"
            />

            <div class="flex flex-wrap items-center gap-1">
              <UButton icon="i-lucide-scissors" label="Split" color="neutral" variant="soft" size="lg" class="min-h-11" :disabled="locked || tooMany" @click="split" />
              <template v-if="selPart">
                <UButton icon="i-lucide-trash-2" label="Delete part" color="error" variant="soft" size="lg" class="min-h-11" :disabled="locked || parts.length < 2" @click="deleteSelected" />
                <UButton icon="i-lucide-x" aria-label="Let go of the part" color="neutral" variant="ghost" size="lg" :class="TOOL" @click="sel = null" />
              </template>
              <template v-else-if="gapSel !== null">
                <UButton icon="i-lucide-undo-2" :label="`Put back ${gapLen.toFixed(1)} s`" color="primary" variant="soft" size="lg" class="min-h-11" :disabled="locked" @click="putBack" />
                <UButton icon="i-lucide-x" aria-label="Close" color="neutral" variant="ghost" size="lg" :class="TOOL" @click="gapSel = null" />
              </template>
              <div class="ml-auto flex gap-1">
                <UButton icon="i-lucide-zoom-out" aria-label="Zoom out" color="neutral" variant="ghost" size="lg" :class="TOOL" @click="timeline?.zoomBy(1 / 1.5)" />
                <UButton icon="i-lucide-zoom-in" aria-label="Zoom in" color="neutral" variant="ghost" size="lg" :class="TOOL" @click="timeline?.zoomBy(1.5)" />
              </div>
            </div>

            <p class="text-sm text-muted">
              <template v-if="selPart">
                Part {{ (sel ?? 0) + 1 }} of {{ parts.length }} selected, {{ (selPart[1] - selPart[0]).toFixed(1) }} s. Drag its yellow ends to trim it, or delete it.
              </template>
              <template v-else-if="gapSel !== null">
                {{ gapLen.toFixed(1) }} s were cut out here.
              </template>
              <template v-else-if="coarse">
                Scroll the strip to move through the clip. Drag the yellow ends to trim, split at the white line, then tap a part to select it. Pinch to zoom.
              </template>
              <template v-else>
                Click the strip to move the playhead. Drag the yellow ends to trim, split at the playhead, then click a part to select it.
              </template>
            </p>
            <p v-if="tooShort" class="text-sm text-error">
              The clip has to stay at least {{ ed.min_len }} s long.
            </p>

            <UTabs v-model="tab" :items="TABS" :content="false" size="sm" class="w-full" />

            <fieldset :disabled="locked" class="min-w-0 space-y-3 disabled:opacity-60">
              <!-- Captions -->
              <template v-if="tab === 'captions'">
                <p v-if="!lines.length" class="text-sm text-muted">
                  This clip has no captions.
                </p>
                <template v-else>
                  <p class="text-sm text-muted">
                    Fix a misheard word in its line. Lines keep their timing; an empty line is removed.
                  </p>
                  <ul class="space-y-2">
                    <li v-for="l in lines" :key="l.i" class="flex items-center gap-1.5" :class="isKept(parts, l.start) ? '' : 'opacity-50'">
                      <UButton :label="clock(l.start)" color="neutral" variant="link" size="sm" class="w-14 shrink-0 px-0 font-mono tabular-nums" @click="seek(l.start)" />
                      <UInput v-model="texts[String(l.i)]" class="min-w-0 flex-1" :aria-label="`Caption at ${clock(l.start)}`" autocapitalize="off" maxlength="200" />
                      <UButton v-if="(texts[String(l.i)] ?? '').trim() !== l.original" icon="i-lucide-rotate-ccw" aria-label="Back to what was recognised" color="neutral" variant="ghost" size="sm" square
                               @click="texts[String(l.i)] = l.original" />
                    </li>
                  </ul>
                </template>
              </template>

              <!-- Layout -->
              <template v-else>
                <p class="text-sm text-muted">
                  Rendered as {{ ed.layout_now?.label }}.
                </p>
                <URadioGroup v-model="layoutKey" :items="layoutItems" variant="card" :ui="{ fieldset: 'gap-2', item: 'p-3' }" />
              </template>
            </fieldset>

            <p class="hidden text-xs text-dimmed lg:block">
              Keys: Space plays, arrows move 0.1 s (with Shift 1 s), S or Ctrl+B splits, Delete removes the selected part, Q and W trim the part to the playhead, Ctrl+Z undoes, Ctrl+Shift+Z redoes, + and - zoom.
            </p>
          </div>
        </div>
        <UAlert v-else-if="!pending" color="neutral" variant="subtle" icon="i-lucide-video-off" description="The video files of this clip are deleted." />
      </template>
    </PageBody>

    <ActionBar v-if="ed && ed.base_url">
      <UButton v-if="canRestore" label="Restore original" icon="i-lucide-history" color="error" variant="soft" size="lg" :loading="busy === 'undo'" @click="restoreOriginal" />
      <UButton v-if="dirty && !pending" label="Reset" icon="i-lucide-rotate-ccw" color="neutral" variant="soft" size="lg" @click="reset" />
      <UButton label="Save edit" icon="i-lucide-save" size="lg" :disabled="!canSave" :loading="busy === 'save' || pending" @click="save" />
    </ActionBar>
  </div>
</template>
