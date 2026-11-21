<script setup lang="ts">
import type { CandCard } from '~/utils/types'
import { dayTime } from '~/utils/text'

defineProps<{ item: CandCard, channel?: string }>()
</script>

<template>
  <NuxtLink
    :to="{ path: `/c/${encodeURIComponent(item.id)}`, query: channel ? { channel } : {} }"
    class="block overflow-hidden rounded-xl border border-default bg-elevated/50 transition hover:border-primary/60"
  >
    <div class="relative aspect-[9/16] bg-black">
      <img v-if="item.thumb" :src="item.thumb" loading="lazy" alt="" class="size-full object-cover">
      <div v-else class="grid size-full place-items-center text-xs text-dimmed">
        {{ item.status }}
      </div>
      <UBadge
        v-if="item.verdict"
        :label="item.badge || item.verdict"
        :color="item.verdict === 'accept' ? 'success' : item.verdict === 'reject' ? 'error' : 'neutral'"
        variant="solid"
        size="sm"
        class="absolute right-1.5 top-1.5"
      />
    </div>
    <div class="px-2 py-1.5 text-xs">
      <p class="truncate font-bold">
        {{ item.login }}
      </p>
      <p class="text-muted">
        {{ dayTime(item.media_onset) }} · {{ Math.round(item.duration_s) }}s · x{{ (item.peak_ratio || 0).toFixed(1) }}
        <span v-if="item.preset !== 'short'"> · {{ item.preset }}</span>
      </p>
    </div>
  </NuxtLink>
</template>
