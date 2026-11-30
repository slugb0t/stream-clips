<script setup lang="ts">
import type { ResultLibraryClip, ResultGroup, Results } from '~/utils/types'
import { refDebounced } from '@vueuse/core'
import { ago, compact } from '~/utils/text'

// How posted clips did: per platform, which kinds of clips do well, the best and worst, and
// what still needs its numbers. Numbers are added on each clip's page.
const route = useRoute()
const days = ref(['7', '30', 'all'].includes(String(route.query.days)) ? String(route.query.days) : '30')
const platform = ref(typeof route.query.platform === 'string' ? route.query.platform : 'all')
const kind = ref('all')
const login = ref('')
const search = ref('')
const sort = ref('newest')
const page = ref(1)
const debouncedSearch = refDebounced(search, 300)
const query = computed(() => ({ days: days.value, platform: platform.value === 'all' ? '' : platform.value, library: '1', kind: kind.value, login: login.value, search: debouncedSearch.value, sort: sort.value, page: page.value }))
const { data, error, refresh, status } = await useFetch<Results>('/api/results', { query })
watch([days, platform, kind, login, debouncedSearch, sort], () => { page.value = 1 })
const KINDS = [{ label: 'Every clip', value: 'all' }, { label: 'Needs numbers', value: 'needs' }, { label: 'Best results', value: 'best' }, { label: 'Worst results', value: 'worst' }]
const kindItems = [...KINDS, { label: 'With numbers', value: 'numbers' }, { label: 'Settled numbers', value: 'settled' }, { label: 'Early numbers', value: 'early' }]
const sortItems = [{ label: 'Newest first', value: 'newest' }, { label: 'Oldest first', value: 'oldest' }, { label: 'Most views', value: 'views_desc' }, { label: 'Fewest views', value: 'views_asc' }, { label: 'Highest result score', value: 'score_desc' }, { label: 'Lowest result score', value: 'score_asc' }, { label: 'Highest engagement', value: 'engagement' }]
const streamerItems = computed(() => [{ label: 'Any streamer', value: '' }, ...(data.value?.library?.streamers ?? []).map(value => ({ label: value, value }))])
const activeFilters = computed(() => [
  ...(kind.value !== 'all' ? [{ key: 'kind', label: kindItems.find(k => k.value === kind.value)?.label ?? kind.value, clear: () => { kind.value = 'all' } }] : []),
  ...(login.value ? [{ key: 'login', label: login.value, clear: () => { login.value = '' } }] : []),
  ...(search.value ? [{ key: 'search', label: `Search: ${search.value}`, clear: () => { search.value = '' } }] : [])
])
const librarySort = computed({ get: () => kind.value === 'best' ? 'score_desc' : kind.value === 'worst' ? 'score_asc' : sort.value, set: value => { if (kind.value === 'best' || kind.value === 'worst') kind.value = 'settled'; sort.value = value } })

const DAYS = [{ label: '7 days', value: '7' }, { label: '30 days', value: '30' }, { label: 'All', value: 'all' }]
const platformItems = computed(() => [{ label: 'All platforms', value: 'all' }, ...(data.value?.platforms ?? []).map(p => ({ label: p.label, value: p.key }))])
const GROUPS: { key: keyof Results['groups'], title: string, icon: string }[] = [
  { key: 'streamer', title: 'By streamer', icon: 'i-lucide-radio-tower' },
  { key: 'category', title: 'By category', icon: 'i-lucide-gamepad-2' },
  { key: 'tag', title: 'By your tags', icon: 'i-lucide-tags' },
  { key: 'length', title: 'By length', icon: 'i-lucide-timer' },
  { key: 'spike', title: 'By chat reaction', icon: 'i-lucide-messages-square' },
  { key: 'time', title: 'By posting time', icon: 'i-lucide-clock' }
]
const groups = computed(() => GROUPS.map(g => ({ ...g, rows: data.value?.groups[g.key] ?? [] })).filter(g => g.rows.length))

function barWidth(rows: ResultGroup[], r: ResultGroup) {
  const max = Math.max(...rows.map(x => x.median_views), 1)
  return `${Math.max(2, Math.round(100 * r.median_views / max))}%`
}
function lift(r: ResultGroup) {
  return r.lift === null ? '' : `${r.lift.toFixed(1)}x typical`
}
function platformsLine(c: ResultLibraryClip) {
  return c.platforms.map(p => `${p.label}: ${p.views === null ? 'no views yet' : compact(p.views)} views`).join(' / ')
}
const label = (key: string) => key === 'manual' ? 'manual post' : data.value?.platforms.find(p => p.key === key)?.label ?? key
</script>

<template>
  <div>
    <PageHeader title="Results" subtitle="Find what works, compare platforms, and track every posted clip">
      <template #right><UButton icon="i-lucide-refresh-cw" color="neutral" variant="ghost" square :loading="status === 'pending'" aria-label="Refresh" @click="refresh()" /></template>
    </PageHeader>
    <PageBody>
      <div class="flex flex-wrap items-center gap-2"><UTabs v-model="days" :items="DAYS" :content="false" size="sm" class="min-w-0" /><USelect v-model="platform" :items="platformItems" aria-label="Results platform" class="w-44 max-w-full" /></div>
      <LoadError v-if="error" :message="error.message" @retry="refresh()" />
      <template v-else-if="data">
<section>
            <SectionTitle title="What works" icon="i-lucide-sparkles" />
            <p class="mb-3 text-xs text-muted">
              Typical views per clip, against all {{ data.counted }} clips with settled numbers ({{ compact(data.overall_median_views) }}).
              Clips younger than {{ Math.round(data.steering.min_age_h / 24) }} days are left out here. Fewer than 3 clips is too few to tell.
            </p>
            <p v-if="!groups.length" class="rounded-xl border border-dashed border-default p-5 text-sm text-muted">Patterns will appear once posted clips have settled numbers. Add numbers below or let connected platforms sync them.</p>
            <div v-else class="grid grid-cols-1 gap-3 lg:grid-cols-2">
              <div v-for="g in groups" :key="g.key" class="rounded-xl border border-default bg-elevated/40 p-3">
                <p class="mb-2 flex items-center gap-1.5 text-sm font-semibold">
                  <UIcon :name="g.icon" class="size-4 text-muted" />
                  {{ g.title }}
                </p>
                <ul class="space-y-2">
                  <li
                    v-for="r in g.rows"
                    :key="r.name"
                    :class="r.enough ? '' : 'opacity-50'"
                    :title="`${r.name}: ${r.clips} clip${r.clips === 1 ? '' : 's'}, typical ${compact(r.median_views)} views, result ${r.score} of 100`"
                  >
                    <div class="flex items-baseline gap-2 text-sm">
                      <span class="min-w-0 flex-1 truncate">{{ r.name }}</span>
                      <span class="shrink-0 tabular-nums">{{ compact(r.median_views) }}</span>
                      <span class="w-20 shrink-0 text-right text-xs tabular-nums text-muted">{{ r.enough ? lift(r) : 'too few' }}</span>
                    </div>
                    <div class="mt-1 flex items-center gap-2">
                      <div class="h-1.5 min-w-0 flex-1 rounded-full bg-accented/40">
                        <div class="h-1.5 rounded-full bg-primary" :style="{ width: barWidth(g.rows, r) }" />
                      </div>
                      <span class="w-14 shrink-0 text-right text-xs tabular-nums text-muted">{{ r.clips }} clip{{ r.clips === 1 ? '' : 's' }}</span>
                    </div>
                  </li>
                </ul>
              </div>
            </div>
          </section>
        <UAlert :color="data.steering.active ? 'success' : 'info'" variant="subtle" icon="i-lucide-target" :title="data.steering.active ? 'Your results steer clip selection' : `${data.steering.counted} of ${data.steering.min} clips needed to steer selection`" :description="`Settled results shape clip budgets, ranking, and caption examples. Numbers need to be at least ${Math.round(data.steering.min_age_h / 24)} days after posting to count.`" />
        <ResultAccountAnalytics :tiles="data.tiles" />
        <section id="clip-results" class="scroll-mt-20 space-y-3">
          <SectionTitle title="Add how it did" icon="i-lucide-chart-no-axes-combined"><UBadge :label="`${data.library?.total ?? 0} clips`" color="neutral" variant="subtle" /></SectionTitle>
          <p class="text-xs text-muted">All clip results in one place. Best and worst compare settled result scores, normalized within each platform. Missing numbers sort last.</p>
          <p v-if="data.auto_platforms.length" class="text-xs text-muted">{{ data.auto_platforms.map(label).join(' and ') }} numbers sync automatically. Use Add numbers for manually tracked posts.</p>
          <div class="flex flex-wrap gap-2"><UButton v-for="k in KINDS" :key="k.value" :label="k.label" :variant="kind === k.value ? 'soft' : 'ghost'" :color="kind === k.value ? 'primary' : 'neutral'" size="sm" @click="kind = k.value" /></div>
          <div class="flex flex-wrap gap-2">
            <UInput v-model="search" icon="i-lucide-search" placeholder="Search clips or streamers" aria-label="Search clip results" class="min-w-0 flex-1" />
            <UPopover :content="{ align: 'end' }"><UButton icon="i-lucide-list-filter" label="Filters" color="neutral" variant="outline" aria-label="Filter clip results" /><template #content><div class="grid w-72 max-w-[calc(100vw-2rem)] gap-4 overflow-y-auto overscroll-contain p-4" style="max-height: min(70dvh, calc(var(--reka-popover-content-available-height, 100dvh) - 5rem))"><UFormField label="Numbers"><USelect v-model="kind" :items="kindItems" aria-label="Clip number status" class="w-full" /></UFormField><UFormField label="Streamer"><USelect v-model="login" :items="streamerItems" aria-label="Results streamer" class="w-full" /></UFormField></div></template></UPopover>
            <USelect v-model="librarySort" :items="sortItems" aria-label="Sort clip results" class="w-48 max-w-full" />
          </div>
          <div v-if="activeFilters.length" class="flex flex-wrap gap-2"><FilterChip v-for="f in activeFilters" :key="f.key" :label="f.label" @remove="f.clear" /></div>
          <div v-if="data.library?.items.length" class="divide-y divide-default overflow-hidden rounded-xl border border-default" :class="status === 'pending' && 'opacity-60'">
            <NuxtLink v-for="c in data.library.items" :key="c.id" :to="`/p/${encodeURIComponent(c.id)}${c.needs.length ? '?stats=1' : ''}`" class="flex items-center gap-3 p-3 hover:bg-elevated">
              <img v-if="c.thumb" :src="c.thumb" alt="" class="h-16 w-10 shrink-0 rounded object-cover"><span v-else class="grid h-16 w-10 shrink-0 place-items-center rounded bg-elevated"><UIcon name="i-lucide-film" class="size-4 text-dimmed" /></span>
              <div class="min-w-0 flex-1"><p class="truncate text-sm font-semibold">{{ c.login }}</p><p class="truncate text-xs text-muted">{{ c.caption || c.category || 'Posted clip' }}</p><p class="truncate text-xs text-muted">{{ platformsLine(c) || `Needs ${c.needs.map(label).join(', ')} numbers` }}</p><p class="text-xs text-dimmed">{{ c.posted_at ? ago(c.posted_at) : 'Posting date unavailable' }}<span v-if="c.score !== null"> / Result {{ c.score }}/100</span><span v-if="c.platforms.length && !c.platforms.some(p => p.counted)"> / Early</span></p></div>
              <div class="flex shrink-0 flex-col items-end gap-1"><span class="font-display text-lg font-extrabold tabular-nums">{{ c.views === null ? 'Pending' : compact(c.views) }}</span><span v-if="c.views !== null" class="text-xs text-muted">views</span><UBadge v-if="c.needs.length" label="Add numbers" color="primary" variant="subtle" size="sm" /></div>
            </NuxtLink>
          </div>
          <p v-else class="rounded-xl border border-dashed border-default p-6 text-center text-sm text-muted">{{ activeFilters.length ? 'No clips match these filters. Remove a filter to see more.' : 'Posted clips appear here when numbers are available or ready to add.' }}</p>
          <div v-if="data.library && data.library.pages > 1" class="flex items-center justify-between gap-3"><UButton label="Previous" icon="i-lucide-chevron-left" color="neutral" variant="outline" :disabled="data.library.page <= 1" @click="page = data!.library!.page - 1" /><span class="text-xs text-muted">Page {{ data.library.page }} of {{ data.library.pages }}</span><UButton label="Next" trailing-icon="i-lucide-chevron-right" color="neutral" variant="outline" :disabled="data.library.page >= data.library.pages" @click="page = data!.library!.page + 1" /></div>
        </section>
      </template>
      <USkeleton v-else class="h-64 rounded-xl" />
    </PageBody>
  </div>
</template>
