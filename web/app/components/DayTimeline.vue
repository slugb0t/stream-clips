<script setup lang="ts">
// One day from midnight to midnight: when the auto-pick runs and when each clip goes out.
// Times are local HH:MM strings.
const props = defineProps<{ pick?: string, times: string[] }>()

const toMin = (hm: string) => Number(hm.slice(0, 2)) * 60 + Number(hm.slice(3, 5))
const pos = (hm: string) => `${(100 * toMin(hm)) / 1440}%`
const valid = (hm: string) => /^\d{2}:\d{2}$/.test(hm)

const posts = computed(() => [...props.times].filter(valid).sort().map((t, i) => ({ t, n: i + 1 })))
const TICKS = [0, 6, 12, 18, 24]
const tickLabel = (h: number) => (h === 0 || h === 24 ? '12a' : h === 12 ? '12p' : h < 12 ? `${h}a` : `${h - 12}p`)
</script>

<template>
  <div class="select-none" aria-hidden="true">
    <div class="relative h-12">
      <!-- the day -->
      <div class="absolute inset-x-0 top-5 h-2 rounded-full bg-accented/60" />
      <div
        v-for="h in TICKS"
        :key="h"
        class="absolute top-4 h-4 w-px bg-accented"
        :style="{ left: `${(100 * h) / 24}%` }"
      />
      <!-- the pick -->
      <div
        v-if="pick && valid(pick)"
        class="absolute top-0 flex -translate-x-1/2 flex-col items-center"
        :style="{ left: pos(pick) }"
        :title="`Picks at ${pick}`"
      >
        <span class="flex size-6 items-center justify-center rounded-full bg-warning/20 text-warning ring-2 ring-default">
          <UIcon name="i-lucide-wand-sparkles" class="size-3.5" />
        </span>
      </div>
      <!-- the posts -->
      <div
        v-for="p in posts"
        :key="p.t"
        class="absolute top-0 flex -translate-x-1/2 flex-col items-center"
        :style="{ left: pos(p.t) }"
        :title="`Clip ${p.n} at ${p.t}`"
      >
        <span class="flex size-6 items-center justify-center rounded-full bg-primary text-[11px] font-bold text-inverted ring-2 ring-default">
          {{ p.n }}
        </span>
      </div>
    </div>
    <div class="relative h-4 text-[10px] text-dimmed">
      <span
        v-for="h in TICKS"
        :key="h"
        class="absolute"
        :class="h === 0 ? '' : h === 24 ? '-translate-x-full' : '-translate-x-1/2'"
        :style="{ left: `${(100 * h) / 24}%` }"
      >{{ tickLabel(h) }}</span>
    </div>
  </div>
</template>
