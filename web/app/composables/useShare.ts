import { withDownload } from '~/utils/text'

/** Copy text and share or download a clip's video (from the phone's share sheet when it can). */
export function useShare() {
  const toast = useToast()
  const canShareFiles = typeof navigator !== 'undefined' && typeof navigator.canShare === 'function'
  const sharing = ref<string | null>(null) // the video being fetched for the share sheet

  async function copy(text: string): Promise<void> {
    try {
      await navigator.clipboard.writeText(text)
    } catch {
      const el = document.createElement('textarea')
      el.value = text
      el.setAttribute('readonly', '')
      // 16px so an iPhone does not zoom in; pinned to the top so the page does not jump
      Object.assign(el.style, { position: 'fixed', top: '0', left: '0', opacity: '0', fontSize: '16px' })
      document.body.appendChild(el)
      el.select()
      el.setSelectionRange(0, text.length)
      document.execCommand('copy')
      el.remove()
    }
    toast.add({ title: 'Copied', icon: 'i-lucide-copy-check', color: 'success' })
  }

  async function shareVideo(url: string, name: string): Promise<void> {
    if (sharing.value) return
    sharing.value = url
    try {
      const blob = await (await fetch(url)).blob()
      const file = new File([blob], name, { type: 'video/mp4' })
      if (navigator.canShare && navigator.canShare({ files: [file] })) {
        await navigator.share({ files: [file] })
        return
      }
    } catch (e) {
      if ((e as Error)?.name === 'AbortError') return // closed the share sheet
    } finally {
      sharing.value = null
    }
    window.location.href = withDownload(url)
  }

  return { copy, shareVideo, canShareFiles, sharing }
}
