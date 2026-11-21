// iPhone Safari keeps a zoom level (from a pinch, a double tap or tapping a text box with small
// text) across the app's page changes, and restores it on reload, so pages look wider than the
// screen. Every page starts unzoomed, like a fresh page load: zoom is capped at 1 for a moment,
// then allowed again, so pinching still works.
export default defineNuxtPlugin((nuxtApp) => {
  const meta = document.querySelector<HTMLMetaElement>('meta[name="viewport"]')
  if (!meta) return
  const base = meta.content.replace(/,\s*maximum-scale=[^,]*/g, '')
  let timer: number | undefined

  function unzoom() {
    const vv = window.visualViewport
    if (!vv || vv.scale <= 1.01 || !meta) return
    meta.content = `${base}, maximum-scale=1`
    window.clearTimeout(timer)
    timer = window.setTimeout(() => { meta.content = base }, 400)
  }

  nuxtApp.hook('app:mounted', () => {
    unzoom()
    window.setTimeout(unzoom, 800) // Safari restores the old zoom shortly after loading
  })
  nuxtApp.hook('page:finish', unzoom)
  window.addEventListener('pageshow', unzoom)
})
