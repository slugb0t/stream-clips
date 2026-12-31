import { MODEL_ICONS } from './app/utils/models'

// The review site's app: a single-page app (no server rendering) built into static files that
// clips-web serves next to its JSON API (streamclips/api.py). Nothing is fetched from other
// sites at runtime: fonts are downloaded at build time and icons are bundled.
export default defineNuxtConfig({
  modules: ['@nuxt/ui'],
  ssr: false,
  devtools: { enabled: false },
  telemetry: false,
  css: ['~/assets/css/main.css'],
  app: {
    head: {
      title: 'Clips',
      htmlAttrs: { lang: 'en' },
      meta: [
        { name: 'viewport', content: 'width=device-width, initial-scale=1, viewport-fit=cover' },
        { name: 'theme-color', content: '#0f0d14' },
        { name: 'robots', content: 'noindex, nofollow' }
      ],
      link: [{ rel: 'icon', type: 'image/svg+xml', href: '/favicon.svg' }]
    }
  },
  colorMode: { preference: 'dark', fallback: 'dark' },
  // Fonts come from the pinned @fontsource-variable packages (main.css), not a download at
  // build time: same files every build, and nothing fetched from outside.
  ui: { fonts: false },
  icon: {
    provider: 'none',
    fallbackToApi: false,
    serverBundle: false,
    // Icons Nuxt UI's own components use (the scan finds the app's); none are fetched at runtime.
    clientBundle: { scan: true, sizeLimitKb: 512, icons: [...MODEL_ICONS, 'lucide:instagram', 'lucide:facebook', 'lucide:youtube', 'lucide:music-2', 'lucide:arrow-down', 'lucide:arrow-left', 'lucide:arrow-right', 'lucide:arrow-up', 'lucide:arrow-up-right', 'lucide:check', 'lucide:chevron-down', 'lucide:chevron-left', 'lucide:chevron-right', 'lucide:chevrons-left', 'lucide:chevrons-right', 'lucide:chevron-up', 'lucide:circle-alert', 'lucide:circle-check', 'lucide:circle-x', 'lucide:copy', 'lucide:copy-check', 'lucide:ellipsis', 'lucide:eye', 'lucide:eye-off', 'lucide:file', 'lucide:folder', 'lucide:folder-open', 'lucide:grip-vertical', 'lucide:hash', 'lucide:info', 'lucide:lightbulb', 'lucide:loader-circle', 'lucide:menu', 'lucide:minus', 'lucide:monitor', 'lucide:moon', 'lucide:panel-left-close', 'lucide:panel-left-open', 'lucide:pencil', 'lucide:plus', 'lucide:rotate-ccw', 'lucide:search', 'lucide:square', 'lucide:star', 'lucide:sun', 'lucide:terminal', 'lucide:trash', 'lucide:triangle-alert', 'lucide:upload', 'lucide:x'] }
  },
  // Same code, same files: no random build id, so the deploy's content hash only changes with the code.
  // The same code must build to the same files (the deploy revision is a hash of them): a fixed
  // build id, no app manifest, and the page shell's build time pinned to 0. The Python server
  // answers every app path with index.html, so only that shell is pre-rendered.
  buildId: 'clips',
  experimental: { appManifest: false },
  nitro: { prerender: { crawlLinks: false, routes: ['/'] } },
  hooks: {
    'nitro:init'(nitro) {
      nitro.hooks.hook('prerender:generate', (route) => {
        if (typeof route.contents === 'string') {
          route.contents = route.contents.replace(/(\{"prerenderedAt":1,"serverRendered":2\},)\d+/, (_m: string, head: string) => `${head}0`)
        }
      })
    }
  },
  compatibilityDate: '2026-11-01'
})
