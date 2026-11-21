<script setup lang="ts">
defineProps<{ src: string, poster?: string }>()
</script>

<template>
  <video
    :key="src"
    :src="src"
    :poster="poster"
    controls
    playsinline
    preload="metadata"
    class="mx-auto block aspect-[9/16] h-[62dvh] max-h-[760px] max-w-full rounded-2xl bg-black object-contain shadow-lg shadow-black/40"
  />
</template>
