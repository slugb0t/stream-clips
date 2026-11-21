<script setup lang="ts">
defineProps<{ label: string, value: string | number, sub?: string, icon?: string, to?: string, progress?: number }>()
</script>

<template>
  <NuxtLink :to="to" class="block rounded-xl border border-default bg-elevated/60 p-3 transition hover:border-primary/60">
    <div class="flex items-center gap-1.5 text-xs font-medium text-muted">
      <UIcon v-if="icon" :name="icon" class="size-3.5" />
      {{ label }}
    </div>
    <div class="mt-1 font-display text-2xl font-extrabold">
      {{ value }}
    </div>
    <div v-if="sub" class="text-xs text-muted">
      {{ sub }}
    </div>
    <UProgress v-if="progress !== undefined" :model-value="Math.min(100, progress)" size="sm" class="mt-2" />
  </NuxtLink>
</template>
