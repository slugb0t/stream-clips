<script setup lang="ts">
import { NuxtLink } from '#components'
defineProps<{ label: string, value: string | number, sub?: string, icon?: string, to?: string, progress?: number, action?: boolean }>()
</script>

<template>
  <component :is="action ? 'button' : NuxtLink" :to="action ? undefined : to" :type="action ? 'button' : undefined" class="block w-full rounded-xl border border-default bg-elevated/60 p-3 text-left transition hover:border-primary/60 focus-visible:outline-2 focus-visible:outline-primary">
    <div class="flex items-center gap-1.5 text-xs font-medium text-muted">
      <UIcon v-if="icon" :name="icon" class="size-3.5" />
      {{ label }}
      <UIcon v-if="action" name="i-lucide-pencil" class="ml-auto size-3.5" />
    </div>
    <div class="mt-1 font-display text-2xl font-extrabold">
      {{ value }}
    </div>
    <div v-if="sub" class="text-xs text-muted">
      {{ sub }}
    </div>
    <UProgress v-if="progress !== undefined" :model-value="Math.min(100, progress)" size="sm" class="mt-2" />
  </component>
</template>
