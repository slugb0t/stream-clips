<script setup lang="ts">
defineProps<{ title: string, subtitle?: string, back?: string }>()
</script>

<template>
  <header class="sticky top-0 z-30 border-b border-default bg-default/85 pt-[env(safe-area-inset-top)] backdrop-blur">
    <div class="mx-auto flex h-14 max-w-6xl items-center gap-2 px-4">
      <UButton v-if="back" :to="back" icon="i-lucide-arrow-left" color="neutral" variant="ghost" square aria-label="Back" class="-ml-2" />
      <div class="min-w-0 flex-1">
        <h1 class="truncate font-display text-lg font-bold leading-tight">
          {{ title }}
        </h1>
        <p v-if="subtitle" class="truncate text-xs text-muted">
          {{ subtitle }}
        </p>
      </div>
      <slot name="right" />
    </div>
    <slot name="below" />
  </header>
</template>
