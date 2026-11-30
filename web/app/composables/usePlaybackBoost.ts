import { onScopeDispose, ref, toValue, watch, type MaybeRefOrGetter } from 'vue'
import { useEventListener } from '@vueuse/core'

/** Temporary review speed. Never changes the clip or its saved edit. */
export function usePlaybackBoost(video: MaybeRefOrGetter<HTMLVideoElement | null | undefined>) {
  const boosting = ref(false)
  const held = new Set<'key' | 'pointer'>()
  let boostedVideo: HTMLVideoElement | null = null
  let previousRate = 1
  let timer: ReturnType<typeof setTimeout> | undefined
  let pointer: { id: number, x: number, y: number } | null = null
  let suppressClickUntil = 0

  function start(source: 'key' | 'pointer') {
    const v = toValue(video)
    if (!v || v.paused || v.ended) return
    if (!boostedVideo) {
      boostedVideo = v
      previousRate = v.playbackRate
      v.playbackRate = 2
      boosting.value = true
    }
    held.add(source)
  }

  function stop(source: 'key' | 'pointer') {
    held.delete(source)
    if (held.size) return
    if (boostedVideo) boostedVideo.playbackRate = previousRate
    boostedVideo = null
    boosting.value = false
  }

  function endPointer() {
    clearTimeout(timer)
    timer = undefined
    // A long press must not also trigger tap-to-pause on release.
    if (held.has('pointer')) suppressClickUntil = Date.now() + 700
    pointer = null
    stop('pointer')
  }

  function reset() {
    endPointer()
    stop('key')
  }

  function onPointerDown(e: PointerEvent) {
    if (!e.isPrimary) {
      endPointer()
      return
    }
    if (e.button !== 0 || pointer) return
    const v = toValue(video)
    if (!v || v.paused || v.ended) return
    // Leave the browser's transport and speed controls alone.
    if (v.controls && e.clientY >= v.getBoundingClientRect().bottom - 56) return
    suppressClickUntil = 0
    pointer = { id: e.pointerId, x: e.clientX, y: e.clientY }
    timer = setTimeout(() => {
      timer = undefined
      if (pointer) start('pointer')
    }, 400)
  }

  function onClickCapture(e: MouseEvent) {
    if (Date.now() >= suppressClickUntil) return
    e.preventDefault()
    e.stopImmediatePropagation()
    suppressClickUntil = 0
  }

  function onContextMenu(e: MouseEvent) {
    if (pointer || Date.now() < suppressClickUntil) e.preventDefault()
  }

  useEventListener(window, 'keydown', (e: KeyboardEvent) => {
    if (e.key !== '2' || e.repeat || e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return
    const el = e.target as HTMLElement | null
    if (el?.closest('input, textarea, select, button, a, [contenteditable]:not([contenteditable="false"]), [role="textbox"]')) return
    const dialog = document.querySelector('[role="dialog"]')
    if (dialog && !dialog.contains(toValue(video) ?? null)) return
    start('key')
    if (held.has('key')) e.preventDefault()
  })
  useEventListener(window, 'keyup', (e: KeyboardEvent) => {
    if (e.key === '2' || e.code === 'Digit2' || e.code === 'Numpad2') stop('key')
  })
  useEventListener(window, 'pointermove', (e: PointerEvent) => {
    if (pointer?.id === e.pointerId && Math.hypot(e.clientX - pointer.x, e.clientY - pointer.y) > 12) endPointer()
  }, { passive: true })
  useEventListener(window, ['pointerup', 'pointercancel'], (e: PointerEvent) => {
    if (pointer?.id === e.pointerId) endPointer()
  })
  useEventListener(window, 'blur', reset)
  useEventListener(document, 'visibilitychange', () => {
    if (document.hidden) reset()
  })
  useEventListener(document, 'focusin', (e: FocusEvent) => {
    const el = e.target as HTMLElement | null
    if (el?.closest('input, textarea, select, [contenteditable], [role="dialog"]') && !el.contains(toValue(video) ?? null)) reset()
  })
  useEventListener(video, ['pause', 'ended', 'emptied'], reset)
  watch(() => toValue(video), reset, { flush: 'sync' })
  onScopeDispose(reset)

  return { boosting, reset, onPointerDown, onClickCapture, onContextMenu }
}
