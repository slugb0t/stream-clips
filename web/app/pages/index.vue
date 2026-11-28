<script setup lang="ts">
import type { Today } from '~/utils/types'
import { dayTime } from '~/utils/text'

const { data, error, refresh, status } = await useFetch<Today>('/api/today')

const nextSlot = computed(() => {
  if (!data.value) return ''
  const now = new Date()
  const hm = `${String(now.getHours()).padStart(2, '0')}:${String(now.getMinutes()).padStart(2, '0')}`
  return data.value.plan.slots.find(s => s > hm) || ''
})
const planPct = computed(() => (data.value ? (100 * data.value.plan.count) / Math.max(1, data.value.plan.min) : 0))
const services = computed(() => Object.entries(data.value?.health.services ?? {}))
const allHealthy = computed(() => services.value.every(([, ok]) => ok) && !!data.value?.health.twitch_auth)
const diskPct = computed(() => (data.value ? (100 * data.value.disk.raw_gb) / Math.max(1, data.value.disk.raw_quota_gb) : 0))

// While a new install is being set up, look again every 15 seconds so a finished step (a Twitch
// login from the terminal, a streamer added in another tab) shows without reloading.
let timer: ReturnType<typeof setInterval> | undefined
watch(() => data.value?.setup.done, (done) => {
  clearInterval(timer)
  timer = done === false ? setInterval(() => refresh(), 15000) : undefined
}, { immediate: true })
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
        <GetStarted v-if="!data.setup.done" :setup="data.setup" @refresh="refresh()" />

        <div v-if="data.warnings.length" class="space-y-2">
          <UAlert
            v-for="w in data.warnings"
            :key="w.kind"
            color="warning"
            variant="subtle"
            icon="i-lucide-triangle-alert"
            :title="w.title"
            :description="w.text"
            :actions="w.clip ? [{ label: 'Open the clip', to: `/p/${encodeURIComponent(w.clip)}`, color: 'warning', variant: 'outline' }] : []"
          />
        </div>

        <div class="grid grid-cols-2 gap-3 lg:grid-cols-4">
          <StatTile to="/posts" icon="i-lucide-clapperboard" label="Drafts to review" :value="data.counts.review ?? 0" :sub="data.shortlist && data.counts.held ? `best of each day; ${data.counts.held} held back` : `${data.counts.approved ?? 0} approved, waiting for a slot`" />
          <StatTile
            to="/queue"
            icon="i-lucide-calendar-check"
            label="Posts today"
            :value="`${data.plan.count}`"
            :sub="`aim ${data.plan.min} to ${data.plan.max}${nextSlot ? ', next slot ' + nextSlot : ''}`"
            :progress="planPct"
          />
          <StatTile to="/review" icon="i-lucide-scissors" label="Clips made, 24 h" :value="data.clips_24h" :sub="data.run ? `pilot day ${data.run.day} of ${data.run_days}` : 'no pilot run'" />
          <StatTile to="/streamers" icon="i-lucide-radio-tower" label="Recording" :value="`${data.recording.length} of ${data.slots}`" :sub="data.waiting.length ? `${data.waiting.length} more live, waiting` : 'no one waiting'" />
          <StatTile v-if="data.stats_due" to="/results" icon="i-lucide-chart-no-axes-column" label="Add how it did" :value="data.stats_due" :sub="`posted clip${data.stats_due === 1 ? '' : 's'} waiting for numbers`" />
        </div>

        <section>
          <SectionTitle title="Today's plan" icon="i-lucide-calendar-clock">
            <UBadge v-if="data.autopost.on" label="posting while away" icon="i-lucide-plane" color="success" variant="subtle" size="sm" />
            <UButton to="/queue" label="Queue" trailing-icon="i-lucide-arrow-right" color="neutral" variant="ghost" size="xs" />
          </SectionTitle>
          <div v-if="data.plan.items.length" class="divide-y divide-default overflow-hidden rounded-xl border border-default">
            <NuxtLink
              v-for="p in data.plan.items"
              :key="p.id"
              :to="`/p/${encodeURIComponent(p.id)}`"
              class="flex items-center gap-3 bg-elevated/40 p-2.5 transition hover:bg-elevated"
            >
              <img :src="p.thumb" alt="" class="h-16 w-9 flex-none rounded-md bg-black object-cover">
              <div class="min-w-0 flex-1">
                <p class="text-sm">
                  <span class="font-bold">{{ p.slot || 'unplanned' }}</span> {{ p.login }}
                </p>
                <p class="truncate text-xs text-muted">
                  {{ p.caption }}
                </p>
              </div>
              <UBadge v-if="p.done" label="done" color="success" variant="subtle" icon="i-lucide-check" />
              <UBadge v-else :label="p.status_label" :color="p.status === 'posted' ? 'primary' : 'neutral'" variant="subtle" />
            </NuxtLink>
          </div>
          <div v-else class="rounded-xl border border-dashed border-default p-5 text-center text-sm text-muted">
            Nothing planned for today yet.
            <span v-if="data.plan.autopick_at">If fewer than {{ data.plan.min }} are approved by {{ data.plan.autopick_at }}, the best drafts are auto-picked.</span>
            <div class="mt-3">
              <UButton to="/posts" label="Review drafts" icon="i-lucide-clapperboard" />
            </div>
          </div>
        </section>

        <div class="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <section>
            <SectionTitle title="Recording now" icon="i-lucide-radio" />
            <div class="space-y-2">
              <div
                v-for="s in data.recording"
                :key="s.login"
                class="flex items-center gap-3 rounded-xl border border-default bg-elevated/40 p-2.5"
              >
                <UAvatar :alt="s.login" size="md" />
                <div class="min-w-0 flex-1">
                  <p class="truncate text-sm font-semibold">
                    {{ s.login }}
                  </p>
                  <p class="text-xs text-muted">
                    {{ s.label }}<span v-if="s.viewers"> · {{ s.viewers.toLocaleString() }} viewers</span>
                  </p>
                </div>
                <span class="size-2.5 rounded-full" :class="s.state === 'recording' ? 'bg-success animate-pulse' : 'bg-warning'" />
              </div>
              <p v-if="!data.recording.length" class="text-sm text-muted">
                No one is recording right now.
              </p>
              <p v-if="data.waiting.length" class="text-xs text-muted">
                Also live and waiting for a slot: {{ data.waiting.map(w => w.login).join(', ') }}
              </p>
            </div>
          </section>

          <section>
            <SectionTitle title="Health" icon="i-lucide-heart-pulse">
              <UButton to="/status" label="Status" trailing-icon="i-lucide-arrow-right" color="neutral" variant="ghost" size="xs" />
            </SectionTitle>
            <div class="space-y-3 rounded-xl border border-default bg-elevated/40 p-3">
              <div class="flex flex-wrap gap-1.5">
                <UBadge
                  v-for="[name, ok] in services"
                  :key="name"
                  :label="name"
                  :color="ok ? 'success' : 'error'"
                  variant="subtle"
                  :icon="ok ? 'i-lucide-circle-check' : 'i-lucide-circle-x'"
                />
                <UBadge
                  label="twitch auth"
                  :color="data.health.twitch_auth ? 'success' : 'error'"
                  variant="subtle"
                  :icon="data.health.twitch_auth ? 'i-lucide-circle-check' : 'i-lucide-circle-x'"
                />
              </div>
              <p class="text-xs" :class="allHealthy ? 'text-muted' : 'text-error'">
                {{ allHealthy ? 'Everything is running.' : 'Something is not running: open Status.' }}
              </p>
              <div>
                <div class="mb-1 flex justify-between text-xs text-muted">
                  <span>Raw video</span>
                  <span>{{ data.disk.raw_gb.toFixed(0) }} of {{ data.disk.raw_quota_gb }} GB</span>
                </div>
                <UProgress :model-value="Math.min(100, diskPct)" size="sm" :color="diskPct > 90 ? 'warning' : 'primary'" />
              </div>
            </div>
          </section>
        </div>
      </template>
      <div v-else class="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <USkeleton v-for="i in 4" :key="i" class="h-24 rounded-xl" />
      </div>
    </PageBody>
  </div>
</template>
