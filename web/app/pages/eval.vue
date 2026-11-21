<script setup lang="ts">
import type { Evals } from '~/utils/types'

const { data, error, refresh, status } = await useFetch<Evals>('/api/eval')
const LABEL: Record<string, string> = { missed: 'missed highlight', nothing: 'nothing', unsure: 'unsure' }
const firstUnrated = computed(() => data.value?.items.find(i => !i.verdict)?.id)
</script>

<template>
  <div>
    <PageHeader title="Miss check" :subtitle="data ? `${data.rated} of ${data.items.length} rated` : ''">
      <template #right>
        <UButton icon="i-lucide-refresh-cw" color="neutral" variant="ghost" square :loading="status === 'pending'" aria-label="Refresh" @click="refresh()" />
      </template>
    </PageHeader>
    <PageBody>
      <LoadError v-if="error" :message="error.message" @retry="refresh()" />
      <template v-else-if="data">
        <p class="text-sm text-muted">
          Random 60 s windows from recorded GTA VI time with no chat spike nearby. Mark any that contain a moment worth clipping: that
          measures what the detector misses.
        </p>
        <UButton v-if="firstUnrated" :to="`/e/${encodeURIComponent(firstUnrated)}`" label="Rate the next unrated window" icon="i-lucide-play" block size="lg" />
        <div class="divide-y divide-default overflow-hidden rounded-xl border border-default">
          <NuxtLink
            v-for="e in data.items"
            :key="e.id"
            :to="`/e/${encodeURIComponent(e.id)}`"
            class="flex items-center gap-3 bg-elevated/40 px-3 py-2.5 text-sm transition hover:bg-elevated"
          >
            <span class="flex-1 font-semibold">{{ e.login }}</span>
            <span class="text-xs text-muted">{{ e.time }}</span>
            <UBadge
              :label="e.verdict ? (LABEL[e.verdict] || e.verdict) : 'unrated'"
              :color="e.verdict === 'missed' ? 'error' : e.verdict === 'nothing' ? 'success' : e.verdict ? 'neutral' : 'warning'"
              variant="subtle"
              size="sm"
            />
          </NuxtLink>
        </div>
        <p class="text-xs text-muted">
          Times in {{ data.timezone }}.
        </p>
      </template>
    </PageBody>
  </div>
</template>
