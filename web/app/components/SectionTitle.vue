<script setup lang="ts">
defineProps<{ title: string, icon?: string }>()
</script>

<template>
  <div class="mb-2 flex items-center gap-2">
    <UIcon v-if="icon" :name="icon" class="size-4 text-primary" />
    <h2 class="flex-1 font-display text-sm font-bold uppercase tracking-wide text-toned">
      {{ title }}
    </h2>
    <slot />
  </div>
</template>
