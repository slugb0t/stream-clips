<script setup lang="ts">
defineProps<{ active: boolean }>()
</script>

<template>
  <div class="pointer-events-none absolute inset-x-0 top-4 flex justify-center" role="status" aria-live="polite">
    <span v-if="active" class="rounded-full bg-black/80 px-4 py-1.5 text-sm font-bold tracking-wide text-white shadow-lg backdrop-blur-md">
      2× speed
    </span>
  </div>
</template>
