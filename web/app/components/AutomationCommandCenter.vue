<script setup lang="ts">
import type { Automation, Setup } from '~/utils/types'
const props = defineProps<{ value: Automation, setup: Setup }>()
const stages = [
  { key: 'recording', label: 'Capture', icon: 'i-lucide-radio' },
  { key: 'processing', label: 'Create clips', icon: 'i-lucide-scissors' },
  { key: 'drafting', label: 'Draft posts', icon: 'i-lucide-text' },
  { key: 'publishing', label: 'Publishing', icon: 'i-lucide-send' },
  { key: 'discovery', label: 'Discovery', icon: 'i-lucide-telescope' }
] as const
const active = computed(() => stages.filter(stage => props.value.enabled && props.value[stage.key]).length)
const label = computed(() => !props.value.enabled ? 'Paused' : !active.value ? 'All stages paused' : !props.setup.done ? 'Awaiting setup' : 'On')
</script>

<template>
  <section class="relative isolate overflow-hidden rounded-2xl border border-primary/50 bg-linear-to-br from-primary/15 via-elevated to-elevated p-4 shadow-lg shadow-primary/5 sm:p-5" aria-label="Automation command center">
    <div aria-hidden="true" class="pointer-events-none absolute -top-28 right-0 -z-10 size-80 rounded-full bg-primary/15 blur-3xl" />
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div class="flex items-center gap-3">
        <div class="grid size-11 place-items-center rounded-xl border border-primary/30 bg-primary/15 text-primary"><UIcon name="i-lucide-workflow" class="size-6" /></div>
        <div><p class="text-[10px] font-semibold tracking-widest text-primary uppercase">Automation</p><h2 class="font-display text-xl font-extrabold">Command center</h2></div>
      </div>
      <p role="status" class="flex items-center gap-2 text-sm font-medium" :class="value.enabled && active && setup.done ? 'text-success' : 'text-muted'"><span aria-hidden="true" class="size-2 shrink-0 rounded-full bg-current" />{{ label }}</p>
    </div>
    <p class="mt-3 max-w-2xl text-sm text-muted">{{ !value.enabled ? 'New automated jobs are paused. Your individual stage choices are saved.' : !setup.done ? 'Your pipeline is ready to configure. Connect Twitch and choose your streamers in Settings.' : `${active} of 5 stages enabled. Manage your pipeline from one place.` }}</p>
    <div class="mt-4 grid grid-cols-2 gap-2 sm:grid-cols-5">
      <div v-for="stage in stages" :key="stage.key" class="flex items-center gap-2 rounded-lg border border-default bg-default/50 p-2.5">
        <UIcon :name="stage.icon" class="size-4 shrink-0" :class="value.enabled && value[stage.key] ? 'text-primary' : 'text-muted'" />
        <div class="min-w-0"><p class="text-xs font-medium">{{ stage.label }}</p><p class="text-[10px] text-muted">{{ !value.enabled ? 'Master paused' : value[stage.key] ? 'Enabled' : 'Paused' }}</p></div>
      </div>
    </div>
    <div class="mt-4 flex flex-wrap items-center justify-between gap-3">
      <p class="text-xs text-muted">Publishing also needs a configured account and platform publishing enabled.</p>
      <UButton :to="setup.done ? '/settings#automation' : '/settings#connections'" :label="setup.done ? 'Manage automation' : 'Complete setup'" icon="i-lucide-sliders-horizontal" size="sm" />
    </div>
  </section>
</template>
