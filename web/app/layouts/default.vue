<script setup lang="ts">
import type { NavigationMenuItem } from '@nuxt/ui'
import type { Today } from '~/utils/types'

// Sidebar on wide screens; on a phone a bottom tab bar with More in a drawer. Clip pages (meta
// detail) hide the tab bar: their own action bar sits at the bottom instead.
const route = useRoute()
const moreOpen = ref(false)
const badges = ref<{ review: number, plan: number }>({ review: 0, plan: 0 })

async function loadBadges() {
  try {
    const t = await $fetch<Today>('/api/today')
    badges.value = { review: t.counts.review ?? 0, plan: t.plan.items.filter(i => !i.done).length }
  } catch {
    // badges are a nicety; pages show their own errors
  }
}
loadBadges()
watch(() => route.path, () => {
  moreOpen.value = false
  loadBadges()
})

const main = computed(() => [
  { label: 'Today', icon: 'i-lucide-house', to: '/', match: (p: string) => p === '/' },
  { label: 'Posts', icon: 'i-lucide-clapperboard', to: '/posts', badge: badges.value.review, match: (p: string) => p.startsWith('/posts') || p.startsWith('/p/') },
  { label: 'Queue', icon: 'i-lucide-calendar-check', to: '/queue', badge: badges.value.plan, match: (p: string) => p.startsWith('/queue') },
  { label: 'Streamers', icon: 'i-lucide-radio-tower', to: '/streamers', match: (p: string) => p.startsWith('/streamers') || p.startsWith('/scout') }
])
const more = [
  { label: 'Results', icon: 'i-lucide-chart-no-axes-column', to: '/results' },
  { label: 'Find streamers', icon: 'i-lucide-telescope', to: '/scout' },
  { label: 'Status', icon: 'i-lucide-activity', to: '/status' },
  { label: 'Pilot review', icon: 'i-lucide-clipboard-check', to: '/review' },
  { label: 'Miss check', icon: 'i-lucide-scan-search', to: '/eval' },
  { label: 'Reports', icon: 'i-lucide-file-text', to: '/reports' },
  { label: 'Settings', icon: 'i-lucide-settings', to: '/settings' }
]
const sideItems = computed<NavigationMenuItem[][]>(() => [
  main.value.map(m => ({ label: m.label, icon: m.icon, to: m.to, badge: m.badge || undefined, active: m.match(route.path) })),
  more.map(m => ({ ...m, active: route.path.startsWith(m.to) || (m.to === '/review' && route.path.startsWith('/c/')) || (m.to === '/eval' && route.path.startsWith('/e/')) }))
])
const moreActive = computed(() => more.some(m => route.path.startsWith(m.to)) || /^\/(c|e)\//.test(route.path))
const detail = computed(() => route.meta.detail === true)
</script>

<template>
  <div class="min-h-dvh bg-default">
    <aside class="fixed inset-y-0 left-0 z-40 hidden w-60 flex-col border-r border-default bg-muted/40 px-3 py-4 lg:flex">
      <NuxtLink to="/" class="mb-6 px-2">
        <AppLogo />
      </NuxtLink>
      <UNavigationMenu :items="sideItems" orientation="vertical" highlight color="primary" />
      <div class="mt-auto flex items-center justify-between gap-2 px-1">
        <UButton to="/classic/" external icon="i-lucide-history" label="Classic pages" color="neutral" variant="ghost" size="sm" />
        <UColorModeButton />
      </div>
    </aside>

    <div class="lg:pl-60" :class="detail ? '' : 'pb-[calc(4rem+env(safe-area-inset-bottom))] lg:pb-0'">
      <slot />
    </div>

    <nav
      v-if="!detail"
      class="fixed inset-x-0 bottom-0 z-40 border-t border-default bg-default/90 pb-[env(safe-area-inset-bottom)] backdrop-blur lg:hidden"
    >
      <div class="grid h-16 grid-cols-5">
        <NuxtLink
          v-for="item in main"
          :key="item.to"
          :to="item.to"
          class="flex flex-col items-center justify-center gap-0.5 text-[11px] font-medium"
          :class="item.match(route.path) ? 'text-primary' : 'text-muted'"
        >
          <span class="relative">
            <UIcon :name="item.icon" class="size-6" />
            <span
              v-if="item.badge"
              class="absolute -right-3 -top-1.5 min-w-4 rounded-full bg-primary px-1 text-center text-[10px] font-bold leading-4 text-inverted"
            >{{ item.badge > 99 ? '99+' : item.badge }}</span>
          </span>
          {{ item.label }}
        </NuxtLink>
        <button
          type="button"
          class="flex flex-col items-center justify-center gap-0.5 text-[11px] font-medium"
          :class="moreActive ? 'text-primary' : 'text-muted'"
          @click="moreOpen = true"
        >
          <UIcon name="i-lucide-ellipsis" class="size-6" />
          More
        </button>
      </div>
    </nav>

    <UDrawer v-model:open="moreOpen" title="More">
      <template #body>
        <div class="space-y-1 pb-[env(safe-area-inset-bottom)]">
          <UButton
            v-for="m in more"
            :key="m.to"
            :to="m.to"
            :icon="m.icon"
            :label="m.label"
            color="neutral"
            variant="ghost"
            size="xl"
            block
            class="justify-start"
          />
          <UButton to="/classic/" external icon="i-lucide-history" label="Classic pages" color="neutral" variant="ghost" size="xl" block class="justify-start" />
          <div class="flex items-center justify-between px-3 pt-2 text-sm text-muted">
            Light or dark
            <UColorModeButton />
          </div>
        </div>
      </template>
    </UDrawer>
  </div>
</template>
