<script setup lang="ts">
import type { ChannelStatus, Status } from '~/utils/types'
import { age, ago, compact, dayTime, hoursMinutes } from '~/utils/text'

const { data, error, refresh, status } = await useFetch<Status>('/api/status')
const feed = ref<{ refresh: () => void } | null>(null)
function reload() {
  refresh()
  feed.value?.refresh()
}

const SERVICES: Record<string, string> = { monitor: 'Monitor', chat: 'Chat reader', worker: 'Clip worker' }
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
      :subtitle="data?.run ? `Pilot ${data.run.run_id}, day ${data.run.day} of ${data.run_days}` : 'No pilot run started yet'"
    >
      <template #right>
        <UButton icon="i-lucide-refresh-cw" color="neutral" variant="ghost" square :loading="status === 'pending'" aria-label="Refresh" @click="reload()" />
      </template>
    </PageHeader>
    <PageBody>
      <LoadError v-if="error" :message="error.message" @retry="refresh()" />
      <template v-else-if="data">
        <p v-if="data.run" class="text-sm text-muted">
          {{ dayTime(data.run.started_at) }} to {{ dayTime(data.run.planned_end) }} ({{ data.timezone }})
        </p>
        <div class="flex flex-wrap gap-1.5">
          <UBadge
            v-for="[name, a] in heartbeats"
            :key="name"
            :label="`${SERVICES[name] || name}: ${a === null ? 'no sign' : age(a)}`"
            :icon="a !== null && a < 120 ? 'i-lucide-circle-check' : 'i-lucide-circle-alert'"
            :color="a !== null && a < 120 ? 'success' : 'error'"
            variant="subtle"
            size="lg"
          />
          <UBadge
            :label="data.auth.ok ? 'Twitch sign-in ok' : 'Twitch sign-in failed'"
            :icon="data.auth.ok ? 'i-lucide-circle-check' : 'i-lucide-circle-alert'"
            :color="data.auth.ok ? 'success' : 'error'"
            variant="subtle"
            size="lg"
          />
        </div>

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

        <div class="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <section>
            <SectionTitle title="Chat spikes, last 24 h" icon="i-lucide-sparkles" />
            <div v-if="spikeTotal" class="mb-2 flex h-2 overflow-hidden rounded-full bg-elevated">
              <span
                v-for="s in spikes"
                :key="s.label"
                :class="{ success: 'bg-success', info: 'bg-info', warning: 'bg-warning', error: 'bg-error', neutral: 'bg-(--ui-text-dimmed)' }[s.color]"
                :style="{ width: `${(100 * s.n) / spikeTotal}%` }"
              />
            </div>
            <div class="flex flex-wrap gap-1.5">
              <UBadge v-for="s in spikes" :key="s.label" :label="`${s.label}: ${s.n}`" :color="s.color" variant="subtle" size="lg" />
              <span v-if="!spikes.length" class="text-sm text-muted">none</span>
            </div>
            <p class="mt-2 text-xs text-muted">
              Each spike is a moment chat got much faster than usual.
              <template v-if="data.oldest_queued_age_s">
                The oldest clip waiting to be made has waited {{ hoursMinutes(data.oldest_queued_age_s) }}.
              </template>
              <template v-else>
                No clip is waiting to be made.
              </template>
            </p>
          </section>
          <section>
            <SectionTitle title="Disk" icon="i-lucide-hard-drive" />
            <div class="mb-1 flex justify-between text-xs text-muted">
              <span>Recordings</span><span>{{ data.disk.raw_gb.toFixed(1) }} of {{ data.disk.raw_quota_gb }} GB</span>
            </div>
            <UProgress :model-value="Math.min(100, diskPct)" :color="diskPct > 90 ? 'warning' : 'primary'" />
            <p class="mt-2 text-xs text-muted">
              Media volume used: {{ data.disk.media_used_gb.toFixed(1) }} GB. Old recording pieces are deleted every 10 minutes
              (see Clean-up in the events).
            </p>
          </section>
        </div>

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
