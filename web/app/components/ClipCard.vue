<script setup lang="ts">
import type { PostItem } from '~/utils/types'
import { ago } from '~/utils/text'

const props = defineProps<{ item: PostItem }>()
const statusColor = computed(() => {
  const s = props.item.status
  if (s === 'approved' || s === 'auto_picked') return 'success'
  if (s === 'posted') return 'primary'
  if (s === 'rejected') return 'error'
  return 'neutral'
})
</script>

<template>
  <NuxtLink :to="`/p/${encodeURIComponent(item.id)}`" class="group block overflow-hidden rounded-xl border border-default bg-elevated/50 transition hover:border-primary/60">
    <div class="relative aspect-[9/16] bg-black">
      <img :src="item.thumb_url" loading="lazy" alt="" class="size-full object-cover transition group-hover:opacity-90">
      <span class="absolute left-1.5 top-1.5 rounded-md bg-black/70 px-1.5 py-0.5 text-xs font-bold text-white">
        {{ item.score != null ? item.score.toFixed(1) : '-' }}
      </span>
      <UBadge
        v-if="item.status && item.status !== 'draft'"
        :label="item.status_label || item.status"
        :color="statusColor"
        variant="solid"
        size="sm"
        class="absolute right-1.5 top-1.5"
      />
      <UBadge v-else-if="!item.status" label="no draft" color="neutral" variant="solid" size="sm" class="absolute right-1.5 top-1.5" />
      <div class="absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/85 to-transparent px-2 pb-1.5 pt-8 text-white">
        <p class="truncate text-sm font-bold">
          {{ item.login }}
        </p>
        <p class="text-[11px] text-white/75">
          {{ ago(item.media_onset) }} · {{ Math.round(item.duration_s) }}s<span v-if="item.rating"> · {{ Math.round(item.rating) }}/10</span>
        </p>
      </div>
      <UBadge v-if="item.video_deleted" label="video deleted" color="warning" variant="solid" size="sm" class="absolute bottom-12 left-1.5" />
      <UBadge
        v-if="item.verdict && (!item.status || item.status === 'draft')"
        :label="item.verdict === 'accept' ? 'rated good' : item.verdict === 'reject' ? 'rated bad' : 'not sure'"
        :color="item.verdict === 'accept' ? 'success' : item.verdict === 'reject' ? 'error' : 'neutral'"
        variant="solid"
        size="sm"
        class="absolute bottom-12 right-1.5"
      />
    </div>
    <div class="space-y-0.5 px-2 py-1.5">
      <p class="truncate text-[11px] text-muted">
        {{ item.signal }}
      </p>
      <p class="line-clamp-2 min-h-8 text-xs leading-4">
        {{ item.caption || '' }}
      </p>
    </div>
  </NuxtLink>
</template>
