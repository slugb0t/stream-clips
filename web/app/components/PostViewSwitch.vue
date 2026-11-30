<script setup lang="ts">
import { usePostView } from '~/composables/usePostView'
import type { PostView, PostViewPreference } from '~/composables/usePostView'
import type { PostFilters } from '~/utils/types'
import { filterQuery } from '~/utils/text'
const props = defineProps<{ current: PostView, filters: PostFilters, inverted?: boolean }>()
const { preference, preferred } = usePostView()
async function choose(value: PostViewPreference) {
  preference.value = value
  const view = preferred()
  await navigateTo({ path: view === 'grid' ? '/posts' : '/feed', query: { ...filterQuery(props.filters), ...(view === 'grid' ? { view: 'grid' } : {}) } })
}
</script>

<template>
  <div role="group" aria-label="Post view" class="pointer-events-auto inline-flex shrink-0 items-center gap-0.5 rounded-lg border p-0.5" :class="inverted ? 'border-white/20 bg-black/50 text-white' : 'border-default bg-elevated/50'">
    <button v-for="view in (['grid', 'feed'] as const)" :key="view" type="button" :aria-label="`${view === 'grid' ? 'Grid' : 'Feed'} view`" :aria-pressed="current === view" class="inline-flex items-center gap-1 rounded-md px-2 py-1.5 text-xs font-medium transition focus-visible:outline-2 focus-visible:outline-primary" :class="current === view ? 'bg-primary text-inverted' : inverted ? 'text-white/80 hover:bg-white/10' : 'text-muted hover:bg-elevated'" @click="choose(view)">
      <UIcon :name="view === 'grid' ? 'i-lucide-layout-grid' : 'i-lucide-gallery-vertical-end'" class="size-3.5" />{{ view === 'grid' ? 'Grid' : 'Feed' }}
    </button>
    <UTooltip text="Use device default: Feed on mobile, Grid on desktop">
      <button type="button" aria-label="Use device default" :aria-pressed="preference === 'auto'" class="grid size-7 place-items-center rounded-md focus-visible:outline-2 focus-visible:outline-primary" :class="preference === 'auto' ? 'text-primary' : inverted ? 'text-white/70' : 'text-muted'" @click="choose('auto')"><UIcon name="i-lucide-rotate-ccw" class="size-3.5" /></button>
    </UTooltip>
  </div>
</template>
