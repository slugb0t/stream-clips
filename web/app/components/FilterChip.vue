<script setup lang="ts">
defineProps<{ label: string }>()
defineEmits<{ remove: [] }>()
</script>

<template>
  <span class="inline-flex max-w-full items-center gap-1 rounded-full border border-primary/20 bg-primary/10 py-1 pl-3 pr-1 text-xs font-medium text-primary">
    <span class="truncate">{{ label }}</span>
    <button type="button" :aria-label="`Remove filter: ${label}`" class="grid size-6 shrink-0 place-items-center rounded-full hover:bg-primary/15 focus-visible:outline-2" @click="$emit('remove')"><UIcon name="i-lucide-x" class="size-3.5" /></button>
  </span>
</template>
