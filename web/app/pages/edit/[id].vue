<script setup lang="ts">
import type { ClipEdit, ClipEditResult } from '~/utils/types'
import type { Part } from '~/utils/edit'
import { clock, gaps, isKept, keptLength, removeRange, removed, restoreGap, sameParts, skipTo, trimEnd, trimStart } from '~/utils/edit'
import { errorText } from '~/utils/text'

// The clip editor: trim the start and end, cut out dead parts, fix caption words and switch the
// layout. Saving renders the edit on the server (editor.py); the clip's video then is the edited
// one, so Share, Download, Instagram and Facebook all use it. Every edit starts from the clip as
// it was first rendered, so changing or undoing one loses nothing.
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
const tab = ref('trim')
const previewOn = ref(true)
const busy = ref<string | null>(null)

const vid = ref<HTMLVideoElement | null>(null)
const track = ref<HTMLElement | null>(null)
const now = ref(0)
const playing = ref(false)
const cutFrom = ref<number | null>(null)

const PENDING = ['queued', 'rendering', 'undo', 'undoing']
const pending = computed(() => PENDING.includes(ed.value?.state ?? ''))
const dur = computed(() => ed.value?.duration ?? 0)
const lines = computed(() => ed.value?.lines ?? [])

function snapshot(): string {
  return JSON.stringify({ p: parts.value, t: changedTexts(), l: layoutKey.value })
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

function fill(e: ClipEdit) {
  ed.value = e
  parts.value = e.edit.segments.map(p => [p[0], p[1]] as Part)
  for (const k of Object.keys(texts)) delete texts[k]
  for (const l of e.lines ?? []) texts[String(l.i)] = l.text
  layoutKey.value = e.edit.layout ?? e.layout_now?.key ?? ''
  cutFrom.value = null
  saved.value = snapshot()
}

let poll: ReturnType<typeof setTimeout> | null = null
function stopPoll() {
  if (poll) clearTimeout(poll)
  poll = null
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
  } catch (err) {
    loadError.value = errorText(err)
  }
}
watch(id, () => {
  ed.value = null
  load()
}, { immediate: true })
onBeforeUnmount(stopPoll)

// -- playback -------------------------------------------------------------------------------
const pct = (t: number) => `${(100 * Math.min(Math.max(t, 0), dur.value || 1)) / (dur.value || 1)}%`
function seek(t: number) {
  const v = vid.value
  const at = Math.min(Math.max(t, 0), Math.max(0, dur.value - 0.05))
  now.value = at
  if (v) v.currentTime = at
}
function toggle() {
  const v = vid.value
  if (!v) return
  if (v.paused) {
    if (previewOn.value && skipTo(parts.value, v.currentTime) === 'end') seek(parts.value[0]?.[0] ?? 0)
    v.play().catch(() => {})
  } else {
    v.pause()
  }
}
let raf = 0
function tick() {
  const v = vid.value
  if (v) {
    now.value = v.currentTime
    if (previewOn.value && !v.paused && cutFrom.value === null) {
      const to = skipTo(parts.value, v.currentTime)
      if (to === 'end') {
        v.pause()
        seek(parts.value[0]?.[0] ?? 0)
      } else if (to !== null) {
        v.currentTime = to
      }
    }
  }
  raf = requestAnimationFrame(tick)
}
onMounted(() => {
  raf = requestAnimationFrame(tick)
})
onBeforeUnmount(() => cancelAnimationFrame(raf))

// Drag on the timeline to move the playhead.
let dragging = false
function fromPointer(ev: PointerEvent) {
  const r = track.value?.getBoundingClientRect()
  if (!r || !r.width) return
  seek(((ev.clientX - r.left) / r.width) * dur.value)
}
function onDown(ev: PointerEvent) {
  dragging = true
  ;(ev.currentTarget as HTMLElement).setPointerCapture?.(ev.pointerId)
  vid.value?.pause()
  fromPointer(ev)
}
function onMove(ev: PointerEvent) {
  if (dragging) fromPointer(ev)
}
function onUp() {
  dragging = false
}

// -- the edit -----------------------------------------------------------------------------
const kept = computed(() => keptLength(parts.value))
const startAt = computed(() => parts.value[0]?.[0] ?? 0)
const endAt = computed(() => parts.value[parts.value.length - 1]?.[1] ?? dur.value)
const cuts = computed(() => gaps(parts.value))
const removedParts = computed(() => removed(parts.value, dur.value))
const tooShort = computed(() => kept.value < (ed.value?.min_len ?? 3))
const tooMany = computed(() => parts.value.length >= (ed.value?.max_segments ?? 12))
const sizeMb = computed(() => {
  const e = ed.value
  if (!e?.mb_per_s) return null
  const mb = e.mb_per_s * kept.value
  return e.max_mb ? Math.min(mb, e.max_mb) : mb
})

function setStart(t: number) {
  parts.value = trimStart(parts.value, Math.min(t, endAt.value - (ed.value?.min_len ?? 3)))
}
function setEnd(t: number) {
  parts.value = trimEnd(parts.value, Math.max(t, startAt.value + (ed.value?.min_len ?? 3)), dur.value)
}
function markCut() {
  if (cutFrom.value === null) {
    vid.value?.pause()
    cutFrom.value = now.value
    return
  }
  const a = cutFrom.value
  cutFrom.value = null
  if (Math.abs(now.value - a) < 0.2) {
    toast.add({ title: 'Move the playhead to where the cut ends first', color: 'neutral', icon: 'i-lucide-info' })
    return
  }
  const next = removeRange(parts.value, a, now.value)
  if (keptLength(next) < (ed.value?.min_len ?? 3) || !next.length) {
    toast.add({ title: 'That would leave too little of the clip', color: 'warning', icon: 'i-lucide-triangle-alert' })
    return
  }
  parts.value = next
}
function putBack(i: number) {
  parts.value = restoreGap(parts.value, i)
}
function playAround(a: number) {
  seek(Math.max(0, a - 1.5))
  vid.value?.play().catch(() => {})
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
const canUndo = computed(() => !!ed.value && !pending.value && !ed.value.blocked && (ed.value.edited_dur !== null || ed.value.state === 'failed'))

async function save() {
  const e = ed.value
  if (!e || !canSave.value) return
  const lay = layoutKey.value !== (e.edit.layout ?? e.layout_now?.key) ? ` in the ${layoutLabel.value} layout` : ''
  const ok = await confirm({
    title: 'Save this edit?',
    description: `The clip becomes ${kept.value.toFixed(1)} s${lay}. Share, Download, Instagram and Facebook then use the edited video. You can undo it later.`,
    confirmLabel: 'Save edit',
    color: 'primary'
  })
  if (!ok) return
  vid.value?.pause()
  busy.value = 'save'
  const res = await api.post<ClipEditResult>(`/api/edit/${encodeURIComponent(id.value)}`, {
    action: 'save', segments: parts.value, texts: changedTexts(), layout: layoutKey.value || null
  })
  busy.value = null
  if (!res?.ok) return
  toast.add({ title: res.message.charAt(0).toUpperCase() + res.message.slice(1), color: 'info', icon: 'i-lucide-loader-circle' })
  if (res.edit) ed.value = res.edit
  load('save')
}
async function undoAll() {
  if (!canUndo.value) return
  const ok = await confirm({ title: 'Undo all edits?', description: 'The clip goes back to how it was first rendered.', confirmLabel: 'Undo edits', color: 'error' })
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

// Desktop keys: Space plays, I and O set the start and end, C marks a cut, arrows nudge.
function onKey(ev: KeyboardEvent) {
  const el = ev.target as HTMLElement | null
  if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.isContentEditable)) return
  if (ev.metaKey || ev.ctrlKey || ev.altKey || !ed.value || pending.value) return
  const step = ev.shiftKey ? 1 : 0.1
  const k = ev.key.toLowerCase()
  if (k === ' ') toggle()
  else if (k === 'i') setStart(now.value)
  else if (k === 'o') setEnd(now.value)
  else if (k === 'c') markCut()
  else if (k === 'arrowleft') seek(now.value - step)
  else if (k === 'arrowright') seek(now.value + step)
  else return
  ev.preventDefault()
}
onMounted(() => window.addEventListener('keydown', onKey))
onBeforeUnmount(() => window.removeEventListener('keydown', onKey))

const TABS = [
  { label: 'Trim', value: 'trim', icon: 'i-lucide-scissors-line-dashed' },
  { label: 'Cut', value: 'cut', icon: 'i-lucide-scissors' },
  { label: 'Captions', value: 'captions', icon: 'i-lucide-captions' },
  { label: 'Layout', value: 'layout', icon: 'i-lucide-layout-panel-top' }
]
const STRIPES = 'repeating-linear-gradient(135deg, rgb(0 0 0 / 0.72) 0 6px, rgb(0 0 0 / 0.5) 6px 12px)'
</script>

<template>
  <div class="pb-24">
    <PageHeader title="Edit clip" :subtitle="subtitle" :back="ed?.page ?? '/posts'" />

    <PageBody>
      <LoadError v-if="loadError" :message="loadError" @retry="load()" />
      <div v-if="!ed && !loadError" class="space-y-3">
        <USkeleton class="mx-auto aspect-[9/16] h-[44dvh] rounded-2xl" />
        <USkeleton class="h-16 w-full rounded-lg" />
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

        <div v-if="ed.base_url" class="grid grid-cols-1 gap-5 lg:grid-cols-[minmax(0,380px)_minmax(0,1fr)]">
          <!-- player and timeline -->
          <div class="min-w-0 space-y-3 lg:sticky lg:top-20 lg:self-start">
            <div class="relative mx-auto aspect-[9/16] h-[44dvh] max-h-[640px] max-w-full lg:h-[62dvh]">
              <video
                ref="vid"
                :src="ed.base_url"
                playsinline
                preload="auto"
                class="size-full rounded-2xl bg-black object-contain shadow-lg shadow-black/40"
                @click="toggle"
                @play="playing = true"
                @pause="playing = false"
              />
              <div v-if="!isKept(parts, now)" class="pointer-events-none absolute left-2 top-2 rounded-md bg-black/70 px-2 py-0.5 text-xs font-medium text-white">
                cut out
              </div>
              <div v-if="previewOther" class="pointer-events-none absolute inset-x-2 bottom-2 rounded-md bg-black/70 px-2 py-1 text-center text-xs text-white">
                The preview shows the current layout. Saving renders it as {{ layoutLabel }}.
              </div>
            </div>

            <div
              ref="track"
              class="relative h-16 w-full touch-none select-none overflow-hidden rounded-lg bg-elevated ring-1 ring-default"
              role="slider"
              aria-label="Playhead"
              :aria-valuemin="0"
              :aria-valuemax="dur"
              :aria-valuenow="now"
              @pointerdown="onDown"
              @pointermove="onMove"
              @pointerup="onUp"
              @pointercancel="onUp"
            >
              <img v-if="ed.filmstrip_url" :src="ed.filmstrip_url" alt="" draggable="false" class="pointer-events-none absolute inset-0 size-full object-fill">
              <div v-for="(r, i) in removedParts" :key="`r${i}`" class="pointer-events-none absolute inset-y-0" :style="{ left: pct(r[0]), width: pct(r[1] - r[0]), backgroundImage: STRIPES }" />
              <div v-for="(p, i) in parts" :key="`k${i}`" class="pointer-events-none absolute inset-y-0 rounded-md ring-2 ring-inset ring-primary" :style="{ left: pct(p[0]), width: pct(p[1] - p[0]) }" />
              <div v-if="cutFrom !== null" class="pointer-events-none absolute inset-y-0 bg-error/45" :style="{ left: pct(Math.min(cutFrom, now)), width: pct(Math.abs(now - cutFrom)) }" />
              <div class="pointer-events-none absolute inset-y-0 w-0.5 -translate-x-1/2 bg-white shadow-[0_0_4px_rgb(0_0_0/0.8)]" :style="{ left: pct(now) }" />
            </div>

            <div class="flex items-center gap-2">
              <UButton :icon="playing ? 'i-lucide-pause' : 'i-lucide-play'" :aria-label="playing ? 'Pause' : 'Play'" color="neutral" variant="soft" square @click="toggle" />
              <UButton icon="i-lucide-chevrons-left" aria-label="Back a second" color="neutral" variant="ghost" square @click="seek(now - 1)" />
              <UButton icon="i-lucide-chevrons-right" aria-label="Forward a second" color="neutral" variant="ghost" square @click="seek(now + 1)" />
              <span class="font-mono text-sm tabular-nums">{{ clock(now) }}</span>
              <USwitch v-model="previewOn" label="Skip cuts" size="sm" class="ml-auto" />
            </div>
          </div>

          <!-- the edit -->
          <div class="min-w-0 space-y-4">
            <UTabs v-model="tab" :items="TABS" :content="false" size="sm" class="w-full" :ui="{ label: 'max-[360px]:hidden' }" />

            <fieldset :disabled="pending || !!ed.blocked" class="min-w-0 space-y-3 disabled:opacity-60">
              <!-- Trim -->
              <template v-if="tab === 'trim'">
                <p class="text-sm text-muted">
                  Play or drag to the moment, then set it as the start or the end.
                </p>
                <div v-for="row in [{ key: 'start', label: 'Start', at: startAt, set: setStart }, { key: 'end', label: 'End', at: endAt, set: setEnd }]" :key="row.key"
                     class="flex flex-wrap items-center gap-2 rounded-xl border border-default p-3">
                  <span class="w-12 text-sm font-medium">{{ row.label }}</span>
                  <UButton :label="clock(row.at)" color="neutral" variant="link" class="font-mono tabular-nums" @click="seek(row.at)" />
                  <div class="ml-auto flex gap-1.5">
                    <UButton label="-0.1" color="neutral" variant="soft" size="sm" @click="row.set(row.at - 0.1)" />
                    <UButton :label="`Set to ${clock(now)}`" icon="i-lucide-map-pin" color="primary" variant="soft" size="sm" @click="row.set(now)" />
                    <UButton label="+0.1" color="neutral" variant="soft" size="sm" @click="row.set(row.at + 0.1)" />
                  </div>
                </div>
              </template>

              <!-- Cut -->
              <template v-else-if="tab === 'cut'">
                <p class="text-sm text-muted">
                  Go to where a dead part starts and tap Cut from here, then go to where it ends and tap Cut to here.
                </p>
                <div class="flex flex-wrap gap-2">
                  <UButton v-if="cutFrom === null" label="Cut from here" icon="i-lucide-scissors" color="primary" :disabled="tooMany" @click="markCut" />
                  <template v-else>
                    <UButton :label="`Cut ${clock(Math.min(cutFrom, now))} to ${clock(Math.max(cutFrom, now))}`" icon="i-lucide-check" color="error" @click="markCut" />
                    <UButton label="Cancel" color="neutral" variant="soft" @click="cutFrom = null" />
                  </template>
                </div>
                <p v-if="tooMany" class="text-xs text-muted">
                  At most {{ ed.max_segments - 1 }} cuts.
                </p>
                <ul v-if="cuts.length" class="divide-y divide-default rounded-xl border border-default">
                  <li v-for="c in cuts" :key="c.i" class="flex flex-wrap items-center gap-2 px-3 py-2">
                    <span class="font-mono text-sm tabular-nums">{{ clock(c.a) }} to {{ clock(c.b) }}</span>
                    <span class="text-xs text-muted">{{ (c.b - c.a).toFixed(1) }} s</span>
                    <div class="ml-auto flex gap-1.5">
                      <UButton label="Play around" icon="i-lucide-play" color="neutral" variant="ghost" size="sm" @click="playAround(c.a)" />
                      <UButton label="Put back" icon="i-lucide-undo-2" color="neutral" variant="soft" size="sm" @click="putBack(c.i)" />
                    </div>
                  </li>
                </ul>
                <p v-else class="text-sm text-dimmed">
                  No cuts yet.
                </p>
              </template>

              <!-- Captions -->
              <template v-else-if="tab === 'captions'">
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

            <p v-if="tooShort" class="text-sm text-error">
              The clip has to stay at least {{ ed.min_len }} s long.
            </p>
            <p class="hidden text-xs text-dimmed lg:block">
              Keys: Space plays, I and O set the start and end, C marks a cut, arrows move 0.1 s (with Shift 1 s).
            </p>
          </div>
        </div>
        <UAlert v-else-if="!pending" color="neutral" variant="subtle" icon="i-lucide-video-off" description="The video files of this clip are deleted." />
      </template>
    </PageBody>

    <ActionBar v-if="ed && ed.base_url">
      <UButton v-if="canUndo" label="Undo edits" icon="i-lucide-history" color="error" variant="soft" size="lg" :loading="busy === 'undo'" @click="undoAll" />
      <UButton v-if="dirty && !pending" label="Reset" icon="i-lucide-rotate-ccw" color="neutral" variant="soft" size="lg" @click="reset" />
      <UButton label="Save edit" icon="i-lucide-save" size="lg" :disabled="!canSave" :loading="busy === 'save' || pending" @click="save" />
    </ActionBar>
  </div>
</template>
