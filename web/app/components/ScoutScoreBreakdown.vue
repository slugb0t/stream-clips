<script setup lang="ts">
import type { ScoutCard } from '~/utils/types'
const props = defineProps<{ value: ScoutCard }>()
const parts = computed(() => props.value.score_parts?.filter(part => part.weight > 0) ?? [])
const colors: Record<string, string> = { moments: 'bg-primary', hours: 'bg-info', free: 'bg-success', viewers: 'bg-warning' }
</script>

<template>
  <details v-if="parts.length" class="rounded-lg border border-default bg-default/40 p-3">
    <summary class="cursor-pointer text-xs font-medium">Why this score? <span class="text-muted">{{ value.score }} / 100</span></summary>
    <div class="mt-3 flex h-2 overflow-hidden rounded-full bg-accented/40" aria-hidden="true">
      <span v-for="part in parts" :key="part.key" :class="colors[part.key]" :style="{ width: `${part.points}%` }" />
    </div>
    <div class="mt-3 space-y-3">
      <div v-for="part in parts" :key="part.key">
        <div class="flex justify-between gap-2 text-xs"><span>{{ part.label }}</span><span class="shrink-0 tabular-nums text-muted">{{ part.points.toFixed(1) }} / {{ (100 * part.weight).toFixed(0) }} pts</span></div>
        <div class="mt-1 h-1.5 overflow-hidden rounded-full bg-accented/40" role="meter" :aria-label="part.label" :aria-valuenow="part.points" :aria-valuemin="0" :aria-valuemax="100 * part.weight" :aria-valuetext="`${part.points.toFixed(1)} of ${(100 * part.weight).toFixed(0)} possible points`"><div class="h-full rounded-full" :class="colors[part.key]" :style="{ width: `${100 * part.value}%` }" /></div>
      </div>
    </div>
    <p class="mt-3 text-[11px] text-muted">Points add up to the rounded score. A high score is a discovery signal, not a prediction of views or clip quality.</p>
  </details>
</template>
