<script setup lang="ts">
import type { ReviewList } from '~/utils/types'

// The pilot's measurement: rate each day's random review set; all candidates by status below.
const route = useRoute()
const router = useRouter()
const q = reactive({
  status: typeof route.query.status === 'string' ? route.query.status : 'ready',
  channel: typeof route.query.channel === 'string' ? route.query.channel : ''
})
const { data, error, refresh, status } = await useFetch<ReviewList>('/api/review', { query: q })
watch(q, () => router.replace({ query: { ...(q.status !== 'ready' ? { status: q.status } : {}), ...(q.channel ? { channel: q.channel } : {}) } }))

const streamerItems = computed(() => [{ label: 'All streamers', value: 'all' }, ...(data.value?.logins ?? []).map(l => ({ label: l, value: l }))])
const channel = computed({ get: () => q.channel || 'all', set: (v: string) => { q.channel = v === 'all' ? '' : v } })
const samplePct = computed(() => (data.value?.sample ? (100 * data.value.sample.done) / Math.max(1, data.value.sample.total) : 0))
</script>

<template>
  <div>
    <PageHeader title="Pilot review" subtitle="Rate each day's random sample">
      <template #right>
        <UButton icon="i-lucide-refresh-cw" color="neutral" variant="ghost" square :loading="status === 'pending'" aria-label="Refresh" @click="refresh()" />
      </template>
    </PageHeader>
    <PageBody>
      <LoadError v-if="error" :message="error.message" @retry="refresh()" />
      <template v-else-if="data">
        <p class="text-sm text-muted">
          Rate each clip as Good, Bad or Not sure, with tags: the pilot report uses these to say how many clips are worth posting per
          streamer. Ratings here and Approve or Reject on Posts both teach the picker; the latest one counts per clip.
        </p>
        <section v-if="data.sample">
          <SectionTitle :title="`Today's review set (day ${data.sample.day})`" icon="i-lucide-dice-5">
            <span class="text-xs text-muted">{{ data.sample.done }} of {{ data.sample.total }} rated</span>
          </SectionTitle>
          <UProgress :model-value="samplePct" class="mb-3" :color="samplePct >= 100 ? 'success' : 'primary'" />
          <div v-if="data.sample.items.length" class="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5">
            <CandTile v-for="c in data.sample.items" :key="c.id" :item="c" />
          </div>
          <p v-else class="text-sm text-muted">
            Not picked yet.
          </p>
        </section>

        <section>
          <SectionTitle title="All candidates" icon="i-lucide-layers" />
          <div class="mb-3 space-y-2">
            <div class="no-scrollbar -mx-4 overflow-x-auto px-4">
              <div class="flex w-max gap-1.5">
                <UButton
                  v-for="s in data.statuses"
                  :key="s"
                  :label="s"
                  size="sm"
                  :color="q.status === s ? 'primary' : 'neutral'"
                  :variant="q.status === s ? 'solid' : 'soft'"
                  @click="q.status = s"
                />
              </div>
            </div>
            <USelect v-model="channel" :items="streamerItems" icon="i-lucide-user" class="w-full sm:w-56" />
          </div>
          <div v-if="data.items.length" class="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5">
            <CandTile v-for="c in data.items" :key="c.id" :item="c" :channel="q.channel" />
          </div>
          <p v-else class="text-sm text-muted">
            None.
          </p>
        </section>
      </template>
    </PageBody>
  </div>
</template>
