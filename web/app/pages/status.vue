<script setup lang="ts">
import type { ChannelStatus, Status } from '~/utils/types'
import { age, ago, compact, hoursMinutes } from '~/utils/text'

const { data, error, refresh, status } = await useFetch<Status>('/api/status')
const feed = ref<{ refresh: () => void } | null>(null)
function reload() {
  refresh()
  feed.value?.refresh()
}

import { isServiceIssue, type HealthIssue } from '~/utils/health'
const helpOpen = ref(false)
const issue = ref<HealthIssue>('monitor')
function showHelp(key: HealthIssue) { issue.value = key; helpOpen.value = true }

const SERVICES: Record<string, string> = { monitor: 'Monitor', chat: 'Chat reader', worker: 'Clip worker', posts: 'Caption and publishing' }
const heartbeats = computed(() => Object.entries(data.value?.heartbeats_age_s ?? {}))
const diskPct = computed(() => (data.value ? (100 * data.value.disk.raw_gb) / Math.max(1, data.value.disk.raw_quota_gb) : 0))
const avatars = computed(() => Object.fromEntries((data.value?.channels ?? []).map(c => [c.login, c.profile?.avatar || ''])))
const byLogin = computed(() => Object.fromEntries((data.value?.channels ?? []).map(c => [c.login, c])))

// what became of the last day's chat spikes, in the words the events use
const SPIKES: { keys: string[], label: string, color: 'success' | 'info' | 'warning' | 'error' | 'neutral' }[] = [
  { keys: ['ready', 'posted'], label: 'Clips made', color: 'success' },
  { keys: ['detected', 'media_ready', 'queued', 'processing'], label: 'Being made', color: 'info' },
  { keys: ['deferred'], label: 'On hold or held back', color: 'neutral' },
  { keys: ['failed'], label: 'Failed', color: 'error' },
  { keys: ['excluded'], label: 'Skipped', color: 'neutral' },
  { keys: ['removed'], label: 'Deleted', color: 'neutral' }
]
const spikes = computed(() => {
  const c = data.value?.candidates_24h ?? {}
  return SPIKES.map(s => ({ ...s, n: s.keys.reduce((n, k) => n + (c[k] ?? 0), 0) })).filter(s => s.n)
})
const spikeTotal = computed(() => spikes.value.reduce((n, s) => n + s.n, 0))

function stateColor(s: string) {
  return ({ recording: 'success', waiting_capacity: 'warning', starting: 'warning', metadata_stale: 'error', unresolved: 'error', other_category: 'info' } as const)[s as 'recording'] ?? 'neutral'
}
function live(c: ChannelStatus) {
  return !!c.profile?.live_since
}
function ring(c: ChannelStatus) {
  if (c.state === 'recording' || c.state === 'starting') return 'ring-2 ring-success ring-offset-2 ring-offset-(--ui-bg)'
  if (live(c)) return 'ring-2 ring-info ring-offset-2 ring-offset-(--ui-bg)'
  return 'opacity-60 grayscale'
}
function liveLine(c: ChannelStatus) {
  const now = data.value?.now ?? Date.now() / 1000
  if (live(c)) {
    return [c.game, c.viewers ? `${compact(c.viewers)} viewers` : '', `live ${hoursMinutes(now - (c.profile.live_since as number))}`]
      .filter(Boolean).join(' · ')
  }
  return c.profile?.last_live ? `Offline · last live ${ago(c.profile.last_live, now)}` : 'Offline'
}

const recordOpen = ref(false)
const recordFor = ref<ChannelStatus | null>(null)
let later: ReturnType<typeof setTimeout> | undefined
onBeforeUnmount(() => clearTimeout(later))
function record(c: ChannelStatus) {
  recordFor.value = c
  recordOpen.value = true
}
function recorded() {
  reload()
  clearTimeout(later)
  later = setTimeout(() => reload(), 45000) // the monitor starts it on its next poll
}
</script>

<template>
  <div>
    <PageHeader
      title="Status"
      subtitle="System health, recording activity, and recent events"
    >
      <template #right>
        <UButton icon="i-lucide-refresh-cw" color="neutral" variant="ghost" square :loading="status === 'pending'" aria-label="Refresh" @click="reload()" />
      </template>
    </PageHeader>
    <PageBody>
      <LoadError v-if="error" :message="error.message" @retry="refresh()" />
      <template v-else-if="data">
        <section id="services" class="scroll-mt-20 space-y-3">
          <SectionTitle title="System health" icon="i-lucide-heart-pulse" />
          <div class="flex flex-wrap gap-2">
            <template v-for="[name, a] in heartbeats" :key="name">
              <UButton v-if="(a === null || a >= 120) && isServiceIssue(name)" :label="`${SERVICES[name]}: needs attention`" icon="i-lucide-circle-alert" color="error" variant="soft" trailing-icon="i-lucide-arrow-up-right" @click="showHelp(name)" />
              <UBadge v-else :label="`${SERVICES[name] || name}: ${a === null ? 'no sign' : age(a)}`" icon="i-lucide-circle-check" color="success" variant="subtle" size="lg" />
            </template>
            <UBadge v-if="data.auth.ok" label="Twitch connected" icon="i-lucide-circle-check" color="success" variant="subtle" size="lg" />
            <UButton v-else to="/settings#connections" label="Reconnect Twitch" icon="i-lucide-circle-alert" color="error" variant="soft" trailing-icon="i-lucide-arrow-right" />
          </div>
        </section>

        <section>
          <SectionTitle title="Channels" icon="i-lucide-tv" />
          <div class="mb-3 flex flex-wrap items-center gap-x-4 gap-y-2 rounded-xl border border-default bg-elevated/40 p-3 text-sm">
            <span class="font-semibold">Recording slots</span>
            <div class="flex items-center gap-1.5">
              <template v-for="i in data.slots.max" :key="i">
                <UTooltip v-if="data.slots.recording[i - 1]" :text="byLogin[data.slots.recording[i - 1] as string]?.name || data.slots.recording[i - 1]">
                  <UAvatar
                    :src="avatars[data.slots.recording[i - 1] as string] || undefined"
                    :alt="data.slots.recording[i - 1]"
                    size="sm"
                    class="ring-2 ring-success"
                  />
                </UTooltip>
                <span v-else class="size-7 rounded-full border-2 border-dashed border-default" aria-label="Free slot" />
              </template>
            </div>
            <span class="text-muted">{{ data.slots.used }} of {{ data.slots.max }} in use</span>
            <span v-if="data.slots.used >= data.slots.max" class="w-full text-xs text-muted sm:w-auto sm:flex-1 sm:text-right">
              <template v-if="data.slots.stops">
                Record on someone else stops {{ byLogin[data.slots.stops]?.name || data.slots.stops }} unless you pick another.
              </template>
              <template v-else>
                Everyone recording was picked by you.
              </template>
            </span>
          </div>
          <div class="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
            <div v-for="c in data.channels" :key="c.login" class="rounded-xl border border-default bg-elevated/40 p-3 text-sm">
              <div class="flex items-start gap-3">
                <div class="relative shrink-0">
                  <UAvatar :src="c.profile?.avatar || undefined" :alt="c.name" size="lg" :class="ring(c)" />
                  <span
                    v-if="c.state === 'recording'"
                    class="absolute -right-1 -bottom-1 size-3 animate-pulse rounded-full bg-error ring-2 ring-(--ui-bg)"
                    aria-label="Recording"
                  />
                </div>
                <div class="min-w-0 flex-1">
                  <div class="flex items-center gap-1.5">
                    <span class="min-w-0 flex-1 truncate font-semibold">{{ c.name }}</span>
                    <UTooltip v-if="c.priority" text="Priority: gets a slot first">
                      <UIcon name="i-lucide-star" class="size-4 shrink-0 text-warning" />
                    </UTooltip>
                    <UBadge :label="c.label" :color="stateColor(c.state)" variant="subtle" size="sm" class="shrink-0" />
                  </div>
                  <p class="truncate text-xs text-muted">
                    {{ liveLine(c) }}
                  </p>
                  <p v-if="live(c) && c.title" class="truncate text-xs text-dimmed" :title="c.title">
                    {{ c.title }}
                  </p>
                  <p v-if="c.state === 'other_category'" class="truncate text-xs text-dimmed">
                    Recorded in {{ c.categories.join(', ') || '-' }}
                  </p>
                </div>
              </div>
              <div class="mt-2 flex items-center gap-x-3 text-xs text-muted">
                <span v-if="c.profile?.followers" class="flex items-center gap-1">
                  <UIcon name="i-lucide-users" class="size-3.5" />{{ compact(c.profile.followers) }}
                </span>
                <span v-if="c.profile?.hours_7d" class="flex items-center gap-1" title="Hours live in the last 7 days">
                  <UIcon name="i-lucide-clock-3" class="size-3.5" />{{ c.profile.hours_7d }} h this week
                </span>
                <span class="flex-1" />
                <UButton
                  v-if="c.record"
                  label="Record"
                  icon="i-lucide-circle-dot"
                  size="xs"
                  color="error"
                  variant="soft"
                  class="-my-1 shrink-0"
                  @click="record(c)"
                />
              </div>
              <p v-if="c.desired" class="mt-1 text-xs text-dimmed">
                Video {{ c.quality || '-' }} {{ age(c.last_segment_age_s) }} · chat {{ age(c.last_chat_age_s) }}
                <span v-if="c.latency_s !== null"> · {{ c.latency_s.toFixed(1) }}s behind live</span>
              </p>
            </div>
          </div>
        </section>

        <div class="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <section class="space-y-3 rounded-xl border border-default bg-elevated/30 p-4">
            <SectionTitle title="Chat spikes" icon="i-lucide-sparkles" />
            <div class="flex justify-between gap-3 text-xs text-muted"><span>Last 24 hours</span><span class="tabular-nums">{{ spikeTotal }} detected</span></div>
            <div class="flex h-2 overflow-hidden rounded-full bg-accented/40" role="img" :aria-label="`${spikeTotal} chat spikes: ${spikes.map(s => `${s.n} ${s.label}`).join(', ')}`">
              <span v-for="s in spikes" :key="s.label" :class="{ success: 'bg-success', info: 'bg-info', warning: 'bg-warning', error: 'bg-error', neutral: 'bg-(--ui-text-dimmed)' }[s.color]" :style="{ width: `${(100 * s.n) / spikeTotal}%` }" />
            </div>
            <div v-if="spikes.length" class="flex flex-wrap gap-1.5"><UBadge v-for="s in spikes" :key="s.label" :label="`${s.label}: ${s.n}`" :color="s.color" variant="subtle" size="sm" /></div>
            <p class="text-xs text-muted">A spike is a moment chat got faster than usual. {{ data.oldest_queued_age_s ? `Oldest clip waiting: ${hoursMinutes(data.oldest_queued_age_s)}.` : 'No clip is waiting to be made.' }}</p>
          </section>
          <section id="storage" class="scroll-mt-20 space-y-3 rounded-xl border border-default bg-elevated/30 p-4">
            <SectionTitle title="Disk" icon="i-lucide-hard-drive"><UButton v-if="diskPct > 90" label="Resolve" color="warning" variant="soft" size="xs" @click="showHelp('storage')" /></SectionTitle>
            <div class="flex justify-between gap-3 text-xs text-muted"><span>Recordings</span><span class="tabular-nums">{{ data.disk.raw_gb.toFixed(1) }} of {{ data.disk.raw_quota_gb }} GB</span></div>
            <UProgress :model-value="Math.min(100, diskPct)" :color="diskPct > 90 ? 'warning' : 'primary'" size="sm" aria-label="Recording disk usage" />
            <p class="text-xs text-muted">Media volume used: {{ data.disk.media_used_gb.toFixed(1) }} GB. Old recording pieces are deleted every 10 minutes (see Clean-up in the events).</p>
          </section>
        </div>
        <HealthHelpModal v-model:open="helpOpen" :issue="issue" />

        <EventFeed ref="feed" :avatars="avatars" />

        <RecordModal
          v-model:open="recordOpen"
          :channel="recordFor"
          :channels="data.channels"
          :slots="data.slots"
          :now="data.now"
          @done="recorded"
        />
      </template>
      <USkeleton v-else class="h-64 rounded-xl" />
    </PageBody>
  </div>
</template>
