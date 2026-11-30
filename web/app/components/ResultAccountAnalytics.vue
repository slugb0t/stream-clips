<script setup lang="ts">
import type { ResultTile } from '~/utils/types'
import { compact } from '~/utils/text'
const props = defineProps<{ tiles: ResultTile[] }>()
const totalViews = computed(() => props.tiles.reduce((n, t) => n + t.views, 0))
const largest = computed(() => Math.max(1, ...props.tiles.map(t => t.views)))
const colors = ['text-primary', 'text-info', 'text-success', 'text-warning']
function share(tile: ResultTile) { return totalViews.value ? Math.round(100 * tile.views / totalViews.value) : 0 }
</script>

<template>
  <section class="space-y-3">
    <SectionTitle title="Account analytics" icon="i-lucide-chart-pie"><span class="text-xs text-muted">{{ compact(totalViews) }} total views</span></SectionTitle>
    <p class="text-xs text-muted">Performance of tracked posts by platform in the selected period. These are clip metrics; follower counts and account-wide reach are not collected.</p>
    <div v-if="tiles.length" class="grid gap-4 sm:grid-cols-2">
      <article v-for="(t, i) in tiles" :key="t.key" class="space-y-4 rounded-2xl border border-default bg-elevated/40 p-4" :class="colors[i % colors.length]">
        <div class="flex items-center justify-between gap-4">
          <div><p class="text-sm font-semibold text-default">{{ t.label }}</p><p class="mt-1 font-display text-3xl font-extrabold tabular-nums">{{ compact(t.views) }}</p><p class="text-xs text-muted">views across {{ t.clips }} clips</p></div>
          <div class="relative size-20 shrink-0"><svg viewBox="0 0 80 80" role="img" :aria-label="`${t.label}: ${share(t)} percent of tracked views`" class="size-full -rotate-90"><circle cx="40" cy="40" r="32" fill="none" stroke="currentColor" stroke-width="7" class="opacity-10" /><circle cx="40" cy="40" r="32" fill="none" stroke="currentColor" stroke-width="7" stroke-linecap="round" pathLength="100" :stroke-dasharray="`${share(t)} 100`" /></svg><span class="absolute inset-0 grid place-items-center text-sm font-bold tabular-nums">{{ share(t) }}%</span></div>
        </div>
        <div><div class="mb-1 flex justify-between gap-2 text-xs text-muted"><span>Views vs. top platform</span><span>{{ Math.round(100 * t.views / largest) }}%</span></div><div class="h-2 overflow-hidden rounded-full bg-accented/40" role="img" :aria-label="`${t.label}: ${compact(t.views)} views`"><div class="h-full rounded-full bg-current" :style="{ width: `${100 * t.views / largest}%` }" /></div></div>
        <dl class="grid grid-cols-2 gap-3 border-t border-default pt-3"><div><dt class="text-xs text-muted">Typical views / clip</dt><dd class="font-display text-lg font-bold tabular-nums text-default">{{ compact(t.median_views) }}</dd></div><div><dt class="text-xs text-muted">Typical engagement</dt><dd class="font-display text-lg font-bold tabular-nums text-default">{{ t.engagement.toFixed(1) }}%</dd></div></dl>
        <p class="text-xs text-muted">{{ t.compared ? `Led in views on ${t.best} of ${t.compared} clips shared across platforms.` : 'Post the same clips on multiple platforms to compare performance.' }}</p>
      </article>
    </div>
    <p v-else class="rounded-xl border border-dashed border-default p-5 text-sm text-muted">No tracked platform numbers yet. Add a posted clip's numbers below to start comparing performance.</p>
  </section>
</template>
