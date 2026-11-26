<script setup lang="ts">
import type { ChannelStatus, Status } from '~/utils/types'
import { age, dayTime } from '~/utils/text'

const api = useApi()
const confirm = useConfirm()
const { data, error, refresh, status } = await useFetch<Status>('/api/status')

const heartbeats = computed(() => Object.entries(data.value?.heartbeats_age_s ?? {}))
const counts = computed(() => Object.entries(data.value?.candidates_24h ?? {}))
const diskPct = computed(() => (data.value ? (100 * data.value.disk.raw_gb) / Math.max(1, data.value.disk.raw_quota_gb) : 0))

function stateColor(s: string) {
  return ({ recording: 'success', waiting_capacity: 'warning', starting: 'warning', metadata_stale: 'error', unresolved: 'error', other_category: 'info' } as const)[s as 'recording'] ?? 'neutral'
}

// Record a live streamer who is not recording: this stream gets a slot until it ends. Live in a
// category they are not recorded in: that category is added to their list first.
const recording = ref<string | null>(null)
let later: ReturnType<typeof setTimeout> | undefined
onBeforeUnmount(() => clearTimeout(later))
async function record(c: ChannelStatus) {
  const other = c.state === 'other_category'
  const ok = await confirm({
    title: other ? `Record ${c.login} in ${c.game}?` : `Record ${c.login} now?`,
    description: (other ? `${c.game} is added to their categories (take it out on the Streamers page). ` : '') +
      'This stream gets a slot until it ends. If every slot is busy, the recording with the lowest priority stops.',
    confirmLabel: 'Record'
  })
  if (!ok) return
  recording.value = c.login
  const res = await api.post<{ ok: boolean, message: string }>('/api/streamers', { action: 'record', login: c.login })
  recording.value = null
  if (res?.ok) {
    api.done(res.message)
    refresh()
    clearTimeout(later)
    later = setTimeout(() => refresh(), 45000) // the monitor starts it on its next poll
  }
}
</script>

<template>
  <div>
    <PageHeader
      title="Status"
      :subtitle="data?.run ? `Pilot ${data.run.run_id}, day ${data.run.day} of ${data.run_days}` : 'No pilot run started yet'"
    >
      <template #right>
        <UButton icon="i-lucide-refresh-cw" color="neutral" variant="ghost" square :loading="status === 'pending'" aria-label="Refresh" @click="refresh()" />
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
            :label="`${name}: ${a === null ? '-' : Math.round(a) + 's'}`"
            :color="a !== null && a < 120 ? 'success' : 'error'"
            variant="subtle"
            size="lg"
          />
          <UBadge label="twitch auth" :color="data.auth.ok ? 'success' : 'error'" variant="subtle" size="lg" />
        </div>

        <section>
          <SectionTitle title="Channels" icon="i-lucide-tv" />
          <div class="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
            <div v-for="c in data.channels" :key="c.login" class="rounded-xl border border-default bg-elevated/40 p-3 text-sm">
              <div class="flex items-center gap-2">
                <span class="flex-1 truncate font-semibold">{{ c.login }}</span>
                <UBadge :label="c.label" :color="stateColor(c.state)" variant="subtle" size="sm" />
              </div>
              <div class="mt-1 flex items-center gap-2">
                <p class="min-w-0 flex-1 truncate text-xs text-muted">
                  <template v-if="c.state === 'other_category'">
                    Recorded in {{ c.categories.join(', ') || '-' }}
                  </template>
                  <template v-else>
                    {{ c.game || '-' }}
                  </template>
                  <span v-if="c.viewers"> · {{ c.viewers.toLocaleString() }} viewers</span>
                </p>
                <UButton
                  v-if="c.record"
                  label="Record"
                  icon="i-lucide-circle-dot"
                  size="xs"
                  color="error"
                  variant="soft"
                  class="-my-1 shrink-0"
                  :loading="recording === c.login"
                  @click="record(c)"
                />
              </div>
              <p v-if="c.desired" class="text-xs text-muted">
                Video {{ c.quality || '-' }} {{ age(c.last_segment_age_s) }} · chat {{ age(c.last_chat_age_s) }}
                <span v-if="c.latency_s !== null"> · latency {{ c.latency_s.toFixed(1) }}s</span>
              </p>
            </div>
          </div>
        </section>

        <div class="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <section>
            <SectionTitle title="Candidates, last 24 h" icon="i-lucide-scissors" />
            <div class="flex flex-wrap gap-1.5">
              <UBadge v-for="[k, v] in counts" :key="k" :label="`${k}: ${v}`" color="neutral" variant="subtle" size="lg" />
              <span v-if="!counts.length" class="text-sm text-muted">none</span>
            </div>
            <p class="mt-2 text-xs text-muted">
              Oldest queued job: {{ Math.round(data.oldest_queued_age_s || 0) }}s
            </p>
          </section>
          <section>
            <SectionTitle title="Disk" icon="i-lucide-hard-drive" />
            <div class="mb-1 flex justify-between text-xs text-muted">
              <span>Raw video</span><span>{{ data.disk.raw_gb.toFixed(1) }} of {{ data.disk.raw_quota_gb }} GB</span>
            </div>
            <UProgress :model-value="Math.min(100, diskPct)" :color="diskPct > 90 ? 'warning' : 'primary'" />
            <p class="mt-2 text-xs text-muted">
              Media volume used: {{ data.disk.media_used_gb.toFixed(1) }} GB
            </p>
          </section>
        </div>

        <section>
          <SectionTitle title="Recent events" icon="i-lucide-list" />
          <div class="divide-y divide-default overflow-hidden rounded-xl border border-default text-xs">
            <div v-for="(e, i) in data.events" :key="i" class="flex gap-2 bg-elevated/30 px-3 py-2">
              <span class="w-28 flex-none text-dimmed">{{ e.time }}</span>
              <div class="min-w-0 flex-1">
                <span class="font-semibold">{{ e.kind }}</span> <span v-if="e.login" class="text-primary">{{ e.login }}</span>
                <p class="break-words text-muted">
                  {{ e.detail }}
                </p>
              </div>
            </div>
          </div>
        </section>
      </template>
      <USkeleton v-else class="h-64 rounded-xl" />
    </PageBody>
  </div>
</template>
