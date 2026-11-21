import type { Ref } from 'vue'
import { useEventListener, useSwipe } from '@vueuse/core'

/**
 * Swipe left / right (next / previous) on a clip page, and keys on a keyboard: J next, K previous,
 * plus the page's own (A approve, R reject...). Swipes that start on the video or a text field
 * and keys pressed while typing are ignored.
 */
export function useClipNav(target: Ref<HTMLElement | null>, h: { next?: () => void, prev?: () => void, keys?: Record<string, () => void> }) {
  let blocked = false
  useEventListener(target, 'touchstart', (e: TouchEvent) => {
    const el = e.target as HTMLElement | null
    blocked = !!el?.closest('video, input, textarea, select, [contenteditable], [data-no-swipe]')
  }, { passive: true })

  const { lengthX, lengthY } = useSwipe(target, {
    threshold: 40,
    passive: true,
    onSwipeEnd(_e, direction) {
      if (blocked) return
      if (Math.abs(lengthX.value) < 90 || Math.abs(lengthY.value) > Math.abs(lengthX.value) * 0.5) return
      if (direction === 'left') h.next?.()
      else if (direction === 'right') h.prev?.()
    }
  })

  useEventListener(window, 'keydown', (e: KeyboardEvent) => {
    if (e.ctrlKey || e.metaKey || e.altKey || e.repeat) return
    const el = e.target as HTMLElement | null
    if (el && (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName))) return
    if (document.querySelector('[role="dialog"]')) return
    const k = e.key.toLowerCase()
    const fn = k === 'j' ? h.next : k === 'k' ? h.prev : h.keys?.[k]
    if (fn) {
      e.preventDefault()
      fn()
    }
  })
}
