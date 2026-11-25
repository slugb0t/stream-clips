<script setup lang="ts">
import type { ClipTimeline } from '~/utils/types'
import type { Part } from '~/utils/edit'
import { keptLength, moveEdge, offsets, rulerStep, shortClock, toEdited, toSource } from '~/utils/edit'

// The clip editor's timeline, laid out in time of the edited clip: every kept part is a block of
// thumbnails with its sound wave, so taking a part out closes the gap. On phones the strip
// scrolls under a fixed line in the middle, which is the playhead (as in CapCut and iMovie); with
// a mouse the playhead is a line to drag, and a click moves it. The yellow handles trim: the
// clip's two ends while no part is selected, the selected part's ends otherwise. Pinch, Ctrl +
// scroll or zoomBy() change the zoom.

const props = defineProps<{
  parts: Part[]
  dur: number
  now: number // the playhead, in seconds of the uncut clip
  sel: number | null
  strip: ClipTimeline | null
  coarse: boolean
  minLen: number
  disabled?: boolean
}>()
const emit = defineEmits<{
  'update:parts': [Part[]]
  'edit-start': [] // before a trim starts changing the parts (for undo)
  'seek': [number]
  'scrub': [boolean] // the timeline is being touched or dragged: pause playback
  'select': [number | null]
  'gap': [number] // the cut-out mark after parts[i] was tapped
}>()

const YELLOW = '#FFD60A'
const PAD_FINE = 20 // room for the handles at the ends with a mouse
const MAX_PPS = 240
const RULER_H = 20
const TRACK_H = 68
const THUMB_H = 50

const scroller = ref<HTMLElement | null>(null)
const content = ref<HTMLElement | null>(null)
const width = ref(0)
let ro: ResizeObserver | null = null

// -- zoom: pixels per second -----------------------------------------------------------------
const kept = computed(() => keptLength(props.parts))
const pad = computed(() => (props.coarse ? width.value / 2 : PAD_FINE))
const minPps = computed(() => {
  const w = props.coarse ? width.value * 0.8 : width.value - 2 * PAD_FINE
  return Math.max(0.5, w / Math.max(kept.value, 1))
})
const zoom = ref<number | null>(null) // null: the default
const pps = computed(() => {
  const def = props.coarse ? Math.min(Math.max(width.value / 12, 24), 40) : minPps.value
  return Math.min(Math.max(zoom.value ?? def, minPps.value), MAX_PPS)
})

// -- layout ------------------------------------------------------------------------------------
interface Drag { i: number, edge: 'start' | 'end', orig: Part, offs: number[], x0: number, id: number }
const drag = shallowRef<Drag | null>(null)

/** Where part j starts on the strip, in edited seconds. While a handle is dragged the other parts
 * stay where they were and the dragged edge follows the finger; letting go closes the gaps. */
function partX(j: number, offs: number[]): number {
  const d = drag.value
  if (!d) return offs[j] ?? 0
  if (j === d.i && d.edge === 'start') return (d.offs[j] ?? 0) + (props.parts[j]![0] - d.orig[0])
  return d.offs[j] ?? 0
}

const tileW = computed(() => (props.strip ? (THUMB_H * props.strip.w) / props.strip.h : THUMB_H * 0.5625))

const blocks = computed(() => {
  const offs = offsets(props.parts)
  const s = props.strip
  const tw = tileW.value
  return props.parts.map(([a, b], j) => {
    const left = pad.value + partX(j, offs) * pps.value
    const w = (b - a) * pps.value
    const tiles: { x: number, pos: string }[] = []
    if (s?.frames) {
      const n = Math.min(Math.ceil(w / tw), 800)
      for (let k = 0; k < n; k++) {
        const t = a + ((k + 0.5) * tw) / pps.value
        const idx = Math.min(Math.max(Math.round(t * s.rate), 0), s.frames - 1)
        tiles.push({ x: k * tw, pos: `${-idx * tw}px 0` })
      }
    }
    let wave = ''
    if (s?.peaks?.length) {
      const r = s.peaks_per_s
      const i0 = Math.max(0, Math.floor(a * r))
      const i1 = Math.min(s.peaks.length - 1, Math.ceil(b * r))
      const top: string[] = []
      const bottom: string[] = []
      for (let i = i0; i <= i1; i++) {
        const h = Math.max(0.04, s.peaks[i] ?? 0) / 2
        top.push(`${i + 0.5} ${(0.5 - h).toFixed(3)}`)
        bottom.unshift(`${i + 0.5} ${(0.5 + h).toFixed(3)}`)
      }
      if (top.length) wave = `M${top.join(' L')} L${bottom.join(' L')} Z`
    }
    return { j, a, b, left, w, tiles, wave, view: s ? `${a * s.peaks_per_s} 0 ${Math.max((b - a) * s.peaks_per_s, 0.01)} 1` : '' }
  })
})
const contentW = computed(() => {
  const right = blocks.value.reduce((m, b) => Math.max(m, b.left + b.w), 0)
  return Math.max(right + pad.value, pad.value * 2 + kept.value * pps.value, width.value)
})
const stripBg = computed(() => {
  const s = props.strip
  return s ? { backgroundImage: `url(${s.url})`, backgroundSize: `${s.frames * tileW.value}px ${THUMB_H}px` } : {}
})

// The yellow trim frame: the selected part, or the whole clip.
const frame = computed(() => {
  const bl = blocks.value
  if (!bl.length) return null
  const one = props.sel !== null && props.sel < bl.length
  const first = one ? bl[props.sel!]! : bl[0]!
  const last = one ? bl[props.sel!]! : bl[bl.length - 1]!
  return {
    left: first.left,
    right: last.left + last.w,
    start: one ? props.sel! : 0,
    end: one ? props.sel! : bl.length - 1
  }
})

// Marks where something was cut out between two parts.
const gaps = computed(() => blocks.value.slice(1)
  .map((b, k) => ({ i: k, x: b.left, len: b.a - props.parts[k]![1] }))
  .filter(g => g.len > 0.05))

const ticks = computed(() => {
  const step = rulerStep(pps.value)
  const out: { x: number, label: string }[] = []
  for (let t = 0; t <= kept.value + 1e-6; t += step) out.push({ x: pad.value + t * pps.value, label: shortClock(t) })
  return out
})

const nowE = computed(() => toEdited(props.parts, props.now))
const playheadX = computed(() => pad.value + nowE.value * pps.value)

// -- scrolling and the playhead --------------------------------------------------------------
let userScroll = false
let lastSet = -1 // where this code last scrolled the strip to; any other position is the user's
let userTimer: ReturnType<typeof setTimeout> | null = null
let pinch: { d0: number, pps0: number } | null = null
let raf = 0

function markUser() {
  if (!userScroll) emit('scrub', true)
  userScroll = true
  if (userTimer) clearTimeout(userTimer)
  userTimer = setTimeout(() => {
    userScroll = false
    emit('scrub', false)
  }, 220)
}

/** Phones: the moment under the middle line becomes the playhead. */
function syncFromScroll() {
  const el = scroller.value
  if (!el || !props.coarse) return
  emit('seek', toSource(props.parts, Math.min(Math.max(el.scrollLeft / pps.value, 0), kept.value)))
}

function setScroll(x: number) {
  const el = scroller.value
  if (!el) return
  el.scrollLeft = Math.max(0, x)
  lastSet = el.scrollLeft
}

function onScroll() {
  const el = scroller.value
  if (!el || !props.coarse || drag.value || pinch) return
  if (!userScroll && Math.abs(el.scrollLeft - lastSet) <= 1) return // this code's own scroll
  markUser()
  if (!raf) {
    raf = requestAnimationFrame(() => {
      raf = 0
      syncFromScroll()
    })
  }
}

/** Keep the playhead in view: under the middle line on phones, on screen with a mouse. */
function follow() {
  const el = scroller.value
  if (!el || drag.value || pinch || userScroll) return
  if (props.coarse) {
    const want = nowE.value * pps.value
    if (Math.abs(el.scrollLeft - want) > 0.5) setScroll(want)
  } else {
    const x = playheadX.value
    if (x < el.scrollLeft + 4 || x > el.scrollLeft + el.clientWidth - 4) setScroll(x - PAD_FINE)
  }
}
watch([nowE, pps, () => props.coarse, width], () => nextTick(follow), { flush: 'post' })

function setZoom(next: number, anchorE: number, anchorX: number) {
  zoom.value = Math.min(Math.max(next, minPps.value), MAX_PPS)
  nextTick(() => setScroll(pad.value + anchorE * pps.value - anchorX))
}

/** Zoom by a factor around the playhead (on phones the middle line; with a mouse, where the
 * playhead is, or the middle of the view when it is off screen). */
function zoomBy(f: number) {
  const el = scroller.value
  if (!el) return
  let anchorX = playheadX.value - el.scrollLeft
  let anchorE = nowE.value
  if (!props.coarse && (anchorX < 0 || anchorX > el.clientWidth)) {
    anchorX = el.clientWidth / 2
    anchorE = (el.scrollLeft + anchorX - pad.value) / pps.value
  }
  setZoom(pps.value * f, anchorE, anchorX)
}
defineExpose({ zoomBy })

function onWheel(ev: WheelEvent) {
  if (!ev.ctrlKey && !ev.metaKey) {
    if (props.coarse) markUser()
    return
  }
  ev.preventDefault()
  const el = scroller.value
  if (!el) return
  const x = props.coarse ? el.clientWidth / 2 : ev.clientX - el.getBoundingClientRect().left
  const e = props.coarse ? nowE.value : (el.scrollLeft + x - pad.value) / pps.value
  setZoom(pps.value * Math.exp(-ev.deltaY * 0.01), e, x)
}

const dist = (t: TouchList) => Math.hypot(t[0]!.clientX - t[1]!.clientX, t[0]!.clientY - t[1]!.clientY)
function onTouchStart(ev: TouchEvent) {
  if (ev.touches.length >= 2) {
    pinch = { d0: Math.max(dist(ev.touches), 1), pps0: pps.value }
    ev.preventDefault()
    return
  }
  if (props.coarse) markUser()
}
function onTouchMove(ev: TouchEvent) {
  if (pinch && ev.touches.length >= 2) {
    ev.preventDefault()
    const el = scroller.value
    const r = el?.getBoundingClientRect()
    const x = props.coarse || !r ? (el?.clientWidth ?? 0) / 2 : (ev.touches[0]!.clientX + ev.touches[1]!.clientX) / 2 - r.left
    const e = props.coarse || !el ? nowE.value : (el.scrollLeft + x - pad.value) / pps.value
    setZoom((pinch.pps0 * dist(ev.touches)) / pinch.d0, e, x)
    return
  }
  if (props.coarse) markUser()
}
function onTouchEnd(ev: TouchEvent) {
  if (ev.touches.length < 2) pinch = null
}
const noGesture = (ev: Event) => ev.preventDefault() // Safari's own pinch zoom of the page

onMounted(() => {
  const el = scroller.value
  if (!el) return
  width.value = el.clientWidth
  ro = new ResizeObserver(() => {
    width.value = el.clientWidth
  })
  ro.observe(el)
  el.addEventListener('wheel', onWheel, { passive: false })
  el.addEventListener('touchstart', onTouchStart, { passive: false })
  el.addEventListener('touchmove', onTouchMove, { passive: false })
  el.addEventListener('touchend', onTouchEnd)
  el.addEventListener('touchcancel', onTouchEnd)
  el.addEventListener('gesturestart', noGesture)
  nextTick(follow)
})
onBeforeUnmount(() => {
  ro?.disconnect()
  const el = scroller.value
  if (el) {
    el.removeEventListener('wheel', onWheel)
    el.removeEventListener('touchstart', onTouchStart)
    el.removeEventListener('touchmove', onTouchMove)
    el.removeEventListener('touchend', onTouchEnd)
    el.removeEventListener('touchcancel', onTouchEnd)
    el.removeEventListener('gesturestart', noGesture)
  }
  if (userTimer) clearTimeout(userTimer)
  cancelAnimationFrame(raf)
})

// -- mouse: click or drag on the ruler or the playhead to move it ------------------------------
let seeking: number | null = null
function eAt(clientX: number): number {
  const r = content.value?.getBoundingClientRect()
  if (!r) return 0
  return Math.min(Math.max((clientX - r.left - pad.value) / pps.value, 0), Math.max(0, kept.value - 0.02))
}
function onSeekDown(ev: PointerEvent) {
  if (props.coarse || ev.button !== 0) return
  seeking = ev.pointerId
  ;(ev.currentTarget as HTMLElement).setPointerCapture?.(ev.pointerId)
  emit('scrub', true)
  emit('seek', toSource(props.parts, eAt(ev.clientX)))
}
function onSeekMove(ev: PointerEvent) {
  if (seeking === ev.pointerId) emit('seek', toSource(props.parts, eAt(ev.clientX)))
}
function onSeekUp(ev: PointerEvent) {
  if (seeking !== ev.pointerId) return
  seeking = null
  emit('scrub', false)
}

function onPartClick(ev: MouseEvent, j: number) {
  if (props.disabled) return
  if (props.coarse) {
    emit('select', props.sel === j ? null : j)
    return
  }
  emit('select', j)
  emit('seek', toSource(props.parts, eAt(ev.clientX)))
}
function onEmptyClick(ev: MouseEvent) {
  if (ev.target === content.value) emit('select', null)
}

// -- trimming with the yellow handles ----------------------------------------------------------
function onHandleDown(ev: PointerEvent, edge: 'start' | 'end') {
  const f = frame.value
  if (props.disabled || !f || ev.button > 0) return
  ev.preventDefault()
  ev.stopPropagation()
  ;(ev.currentTarget as HTMLElement).setPointerCapture?.(ev.pointerId)
  const i = edge === 'start' ? f.start : f.end
  emit('edit-start')
  emit('scrub', true)
  drag.value = { i, edge, orig: [...props.parts[i]!] as Part, offs: offsets(props.parts), x0: ev.clientX, id: ev.pointerId }
}
function onHandleMove(ev: PointerEvent) {
  const d = drag.value
  if (!d || ev.pointerId !== d.id) return
  const dt = (ev.clientX - d.x0) / pps.value
  const next = moveEdge(props.parts, d.i, d.edge, (d.edge === 'start' ? d.orig[0] : d.orig[1]) + dt, props.dur, props.minLen)
  emit('update:parts', next)
  const p = next[d.i]!
  emit('seek', d.edge === 'start' ? p[0] : Math.max(p[0], p[1] - 0.04))
}
function onHandleUp(ev: PointerEvent) {
  const d = drag.value
  if (!d || ev.pointerId !== d.id) return
  drag.value = null
  emit('scrub', false)
  if (props.coarse) nextTick(syncFromScroll) // back to the moment under the middle line
}
</script>

<template>
  <div class="relative select-none" :class="disabled ? 'opacity-60' : ''">
    <div
      ref="scroller"
      class="timeline-scroll overflow-x-auto overflow-y-hidden overscroll-x-contain rounded-lg bg-elevated ring-1 ring-default"
      :style="{ touchAction: 'pan-x' }"
      @scroll.passive="onScroll"
    >
      <div
        ref="content"
        class="relative"
        :style="{ width: `${contentW}px`, height: `${RULER_H + TRACK_H + 14}px` }"
        @click="onEmptyClick"
      >
        <!-- ruler: edited time; with a mouse, click or drag it to move the playhead -->
        <div
          class="absolute inset-x-0 top-0"
          :class="coarse ? '' : 'cursor-pointer'"
          :style="{ height: `${RULER_H}px` }"
          @pointerdown="onSeekDown"
          @pointermove="onSeekMove"
          @pointerup="onSeekUp"
          @pointercancel="onSeekUp"
        >
          <div v-for="t in ticks" :key="t.x" class="pointer-events-none absolute top-0 h-full" :style="{ left: `${t.x}px` }">
            <div class="h-1.5 w-px bg-(--ui-text-dimmed)" />
            <span class="absolute left-1 top-0.5 font-mono text-[10px] leading-none text-dimmed tabular-nums">{{ t.label }}</span>
          </div>
        </div>

        <!-- the kept parts -->
        <div
          v-for="b in blocks"
          :key="b.j"
          class="absolute overflow-hidden rounded-md bg-black"
          :class="[disabled ? '' : 'cursor-pointer', drag?.i === b.j ? 'z-10' : '']"
          :style="{ left: `${b.left + 1}px`, width: `${Math.max(b.w - 2, 1)}px`, top: `${RULER_H + 4}px`, height: `${TRACK_H}px` }"
          :data-part="b.j"
          @click.stop="onPartClick($event, b.j)"
        >
          <div class="pointer-events-none absolute inset-x-0 top-0" :style="{ height: `${THUMB_H}px` }">
            <div
              v-for="(tile, k) in b.tiles"
              :key="k"
              class="absolute top-0 h-full"
              :style="{ ...stripBg, left: `${tile.x}px`, width: `${tileW}px`, backgroundPosition: tile.pos }"
            />
          </div>
          <svg
            v-if="b.wave"
            class="pointer-events-none absolute inset-x-0 bottom-0 w-full text-mint-300/80"
            :style="{ height: `${TRACK_H - THUMB_H}px` }"
            :viewBox="b.view"
            preserveAspectRatio="none"
            aria-hidden="true"
          >
            <path :d="b.wave" fill="currentColor" />
          </svg>
          <div v-if="sel === b.j" class="pointer-events-none absolute inset-0 bg-white/10" />
        </div>

        <!-- where something was cut out -->
        <button
          v-for="g in gaps"
          v-show="!drag"
          :key="`g${g.i}`"
          type="button"
          class="absolute z-20 flex size-7 -translate-x-1/2 items-center justify-center rounded-full bg-default text-highlighted shadow ring-1 ring-default after:absolute after:-inset-2 after:content-['']"
          :style="{ left: `${g.x}px`, top: `${RULER_H + TRACK_H - 6}px` }"
          :aria-label="`${g.len.toFixed(1)} s cut out here`"
          :disabled="disabled"
          @click.stop="emit('gap', g.i)"
        >
          <UIcon name="i-lucide-scissors" class="size-3.5" />
        </button>

        <!-- the yellow trim frame and its handles -->
        <template v-if="frame && !disabled">
          <div
            class="pointer-events-none absolute z-10 rounded-sm border-y-[3px]"
            :style="{ left: `${frame.left}px`, width: `${frame.right - frame.left}px`, top: `${RULER_H + 4}px`, height: `${TRACK_H}px`, borderColor: YELLOW }"
          />
          <div
            v-for="edge in (['start', 'end'] as const)"
            :key="edge"
            class="absolute z-20 flex w-4 touch-none items-center justify-center after:absolute after:-inset-x-3 after:inset-y-0 after:content-['']"
            :class="[edge === 'start' ? 'rounded-l-md' : 'rounded-r-md', 'cursor-ew-resize']"
            :style="{ left: `${edge === 'start' ? frame.left - 16 : frame.right}px`, top: `${RULER_H + 4}px`, height: `${TRACK_H}px`, background: YELLOW }"
            role="slider"
            :aria-label="edge === 'start' ? (sel === null ? 'Start of the clip' : 'Start of the part') : (sel === null ? 'End of the clip' : 'End of the part')"
            :aria-valuenow="edge === 'start' ? parts[frame.start]?.[0] : parts[frame.end]?.[1]"
            :data-handle="edge"
            @pointerdown="onHandleDown($event, edge)"
            @pointermove="onHandleMove"
            @pointerup="onHandleUp"
            @pointercancel="onHandleUp"
          >
            <div class="h-6 w-1 rounded-full bg-black/60" />
          </div>
        </template>

        <!-- the playhead with a mouse -->
        <div
          v-if="!coarse"
          class="absolute top-0 z-30 -translate-x-1/2 cursor-ew-resize touch-none"
          :style="{ left: `${playheadX}px`, height: `${RULER_H + TRACK_H + 8}px` }"
          @pointerdown="onSeekDown"
          @pointermove="onSeekMove"
          @pointerup="onSeekUp"
          @pointercancel="onSeekUp"
        >
          <div class="mx-auto h-3 w-3 rounded-b-sm bg-white shadow-[0_0_0_1px_rgb(0_0_0/0.6)]" />
          <div class="mx-auto h-full w-0.5 bg-white shadow-[0_0_0_1px_rgb(0_0_0/0.6)]" />
        </div>
      </div>
    </div>

    <!-- the playhead on phones: a fixed line in the middle -->
    <div
      v-if="coarse"
      class="pointer-events-none absolute left-1/2 top-0 z-30 -translate-x-1/2"
      :style="{ height: `${RULER_H + TRACK_H + 8}px` }"
    >
      <div class="mx-auto h-3 w-3 rounded-b-sm bg-white shadow-[0_0_0_1px_rgb(0_0_0/0.6)]" />
      <div class="mx-auto h-full w-0.5 bg-white shadow-[0_0_0_1px_rgb(0_0_0/0.6)]" />
    </div>
  </div>
</template>

<style scoped>
.timeline-scroll {
  scrollbar-width: thin;
}
</style>
