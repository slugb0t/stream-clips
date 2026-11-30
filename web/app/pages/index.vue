<script setup lang="ts">
import type { Results, Today } from '~/utils/types'
import { compact, dayTime } from '~/utils/text'

const { data, error, refresh: refreshToday, status } = await useFetch<Today>('/api/today')
const { data: results, error: resultsError, refresh: refreshResults } = await useFetch<Results>('/api/results', { query: { days: '7' } })
const planPct = computed(() => data.value ? 100 * data.value.plan.count / Math.max(1, data.value.plan.min) : 0)
const goalOpen = ref(false)
const trackedPlatforms = computed(() => results.value?.tiles.filter(tile => tile.clips > 0) ?? [])
async function refresh() { await Promise.all([refreshToday(), refreshResults()]) }

// Status is current within 15 seconds; aggregate results refresh once per minute.
let timer: ReturnType<typeof setInterval> | undefined
let ticks = 0
onMounted(() => {
  timer = setInterval(() => {
    refreshToday()
    if (++ticks % 4 === 0) refreshResults()
  }, 15000)
})
onBeforeUnmount(() => clearInterval(timer))
</script>

<template>
  <div>
    <PageHeader title="Today" :subtitle="data ? dayTime(data.now) : ''">
      <template #right>
        <UButton icon="i-lucide-refresh-cw" color="neutral" variant="ghost" square :loading="status === 'pending'" aria-label="Refresh" @click="refresh()" />
      </template>
    </PageHeader>
    <PageBody>
      <LoadError v-if="error" :message="error.message" @retry="refresh()" />
      <template v-else-if="data">
        <div v-if="data.warnings.length" class="space-y-2">
          <UAlert v-for="w in data.warnings" :key="w.kind" color="warning" variant="subtle" icon="i-lucide-triangle-alert"
            :title="w.title" :description="w.text"
            :actions="w.clip ? [{ label: 'Open the clip', to: `/p/${encodeURIComponent(w.clip)}`, color: 'warning', variant: 'outline' }] : []" />
        </div>

        <AutomationCommandCenter :value="data.automation" :setup="data.setup" />
        <SystemHealth v-if="!data.setup.done" :health="data.health" :setup="data.setup" :disk="data.disk" />

        <div class="grid grid-cols-2 gap-3 lg:grid-cols-4">
          <StatTile to="/posts" icon="i-lucide-clapperboard" label="Drafts to review" :value="data.counts.review ?? 0"
            :sub="data.counts.held ? `${data.counts.held} more held back` : 'Ready for your next review'" />
          <StatTile action icon="i-lucide-calendar-check" label="Posts today" :value="data.plan.count" aria-label="Posts today: adjust your daily goal" @click="goalOpen = true"
            :sub="data.autopost.on ? `Automatic schedule: ${data.plan.min} posts` : data.plan.goal_enabled ? `Daily goal: ${data.plan.min} to ${data.plan.max}` : 'No daily goal'"
            :progress="data.plan.goal_enabled ? Math.min(100, planPct) : undefined" title="Adjust your daily posting goal" />
          <StatTile to="/posts?status=all" icon="i-lucide-scissors" label="Clips made, 24 h" :value="data.clips_24h" sub="Portrait clips ready to review" />
          <StatTile to="/streamers" icon="i-lucide-radio-tower" label="Recording" :value="`${data.recording.length} of ${data.slots}`"
            :sub="data.waiting.length ? `${data.waiting.length} live, waiting for a slot` : 'No streamers waiting'" />
        </div>

        <div v-if="data.setup.done" class="grid gap-6 lg:grid-cols-2">
          <SystemHealth v-if="data.setup.done" :health="data.health" :setup="data.setup" :disk="data.disk" />
          <section>
            <SectionTitle title="Recording now" icon="i-lucide-radio">
              <UButton to="/streamers" label="Streamers" trailing-icon="i-lucide-arrow-right" color="neutral" variant="ghost" size="xs" />
            </SectionTitle>
            <div class="space-y-2 rounded-xl border border-default bg-elevated/40 p-4">
              <div v-for="s in data.recording" :key="s.login" class="flex items-center gap-3">
                <UAvatar :alt="s.login" size="md" />
                <div class="min-w-0 flex-1"><p class="truncate text-sm font-semibold">{{ s.login }}</p><p class="text-xs text-muted">{{ s.label }}<span v-if="s.viewers"> - {{ s.viewers.toLocaleString() }} viewers</span></p></div>
                <span class="size-2.5 rounded-full" :class="s.state === 'recording' ? 'bg-success' : 'bg-warning'" />
              </div>
              <template v-if="!data.recording.length">
                <p class="text-sm font-medium">No streams recording</p>
                <p class="text-sm text-muted">{{ !data.setup.done ? 'Complete setup in Settings to begin.' : !data.automation.enabled || !data.automation.recording ? 'Recording is paused in Settings.' : 'Waiting for a watched streamer to go live in an eligible category.' }}</p>
              </template>
              <p v-if="data.waiting.length" class="text-xs text-muted">Waiting for a slot: {{ data.waiting.map(w => w.login).join(', ') }}</p>
            </div>
          </section>
        </div>

        <section>
          <SectionTitle title="Post performance" icon="i-lucide-chart-no-axes-combined">
            <span class="text-xs text-muted">Last 7 days</span>
            <UButton to="/results" label="All results" trailing-icon="i-lucide-arrow-right" color="neutral" variant="ghost" size="xs" />
          </SectionTitle>
          <LoadError v-if="resultsError" message="Post results could not be loaded." @retry="refreshResults()" />
          <div v-else-if="trackedPlatforms.length" class="grid gap-3 sm:grid-cols-2">
            <NuxtLink v-for="tile in trackedPlatforms" :key="tile.key" :to="{ path: '/results', query: { days: '7', platform: tile.key } }" class="rounded-xl border border-default bg-elevated/40 p-4 transition hover:bg-elevated">
              <p class="text-sm font-semibold">{{ tile.label }}</p>
              <p class="mt-2 font-display text-3xl font-extrabold">{{ compact(tile.views) }} <span class="font-sans text-sm font-normal text-muted">views</span></p>
              <div class="mt-3 flex flex-wrap justify-between gap-2 text-xs text-muted"><span>{{ tile.clips }} posts with results</span><span>{{ tile.engagement.toFixed(1) }}% engagement</span></div>
            </NuxtLink>
          </div>
          <div v-else-if="results" class="rounded-xl border border-dashed border-default p-5 text-center">
            <p class="text-sm font-medium">Your post results will appear here</p>
            <p class="mx-auto mt-1 max-w-lg text-sm text-muted">Views and engagement appear after you publish clips and collect their results. Connected Meta accounts can fetch them automatically.</p>
          </div>
          <div v-else class="grid gap-3 sm:grid-cols-2"><USkeleton v-for="i in 2" :key="i" class="h-36 rounded-xl" /></div>
          <NuxtLink v-if="data.stats_due" to="/results" class="mt-3 inline-block text-sm text-primary">{{ data.stats_due }} posted clips waiting for results <span aria-hidden="true">&rarr;</span></NuxtLink>
        </section>

        <section v-if="data.setup.done || data.plan.items.length">
          <SectionTitle title="Today's posts" icon="i-lucide-calendar-clock">
            <UBadge v-if="data.autopost.on" label="Automatic schedule" color="success" variant="subtle" size="sm" />
            <UButton to="/queue" label="View queue" trailing-icon="i-lucide-arrow-right" color="neutral" variant="ghost" size="xs" />
          </SectionTitle>
          <div v-if="data.plan.items.length" class="divide-y divide-default overflow-hidden rounded-xl border border-default">
            <NuxtLink v-for="p in data.plan.items" :key="p.id" :to="`/p/${encodeURIComponent(p.id)}`" class="flex items-center gap-3 bg-elevated/40 p-2.5 transition hover:bg-elevated">
              <img :src="p.thumb" alt="" class="h-16 w-9 flex-none rounded-md bg-black object-cover">
              <div class="min-w-0 flex-1"><p class="text-sm"><span class="font-bold">{{ p.slot || 'Unplanned' }}</span> {{ p.login }}</p><p class="truncate text-xs text-muted">{{ p.caption }}</p></div>
              <UBadge v-if="p.done" label="Done" color="success" variant="subtle" icon="i-lucide-check" />
              <UBadge v-else :label="p.status_label" color="neutral" variant="subtle" />
            </NuxtLink>
          </div>
          <p v-else class="rounded-xl border border-dashed border-default p-5 text-sm text-muted">No posts planned for today. Approved clips appear here when they have a slot.</p>
        </section>
      </template>
      <div v-else class="grid grid-cols-2 gap-3 lg:grid-cols-4"><USkeleton v-for="i in 4" :key="i" class="h-24 rounded-xl" /></div>
    </PageBody>
    <PostingGoalModal v-model:open="goalOpen" @saved="refresh()" />
  </div>
</template>
