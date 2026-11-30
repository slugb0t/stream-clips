<script setup lang="ts">
import { usePlaybackBoost } from '~/composables/usePlaybackBoost'

const props = defineProps<{ src: string, poster?: string }>()
const video = ref<HTMLVideoElement | null>(null)
const playback = usePlaybackBoost(video)
const { boosting } = playback
watch(() => props.src, playback.reset)
</script>

<template>
  <div class="mx-auto w-fit max-w-full">
    <div class="relative">
      <video
        :key="src"
        ref="video"
        :src="src"
        :poster="poster"
        controls
        playsinline
        preload="metadata"
        class="mx-auto block aspect-[9/16] h-[62dvh] max-h-[760px] max-w-full rounded-2xl bg-black object-contain shadow-lg shadow-black/40"
        @pointerdown="playback.onPointerDown"
        @click.capture="playback.onClickCapture"
        @contextmenu="playback.onContextMenu"
      />
      <PlaybackBoostIndicator :active="boosting" />
    </div>
    <p class="mt-2 text-center text-xs text-muted">Hold <kbd class="font-semibold">2</kbd> or press and hold video for 2× speed.</p>
  </div>
</template>

<style scoped>
video { -webkit-touch-callout: none; user-select: none; }
</style>
