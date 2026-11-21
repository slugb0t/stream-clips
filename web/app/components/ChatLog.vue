<script setup lang="ts">
import type { ChatLine } from '~/utils/types'

defineProps<{ lines: ChatLine[] }>()
</script>

<template>
  <div v-if="lines.length" class="max-h-80 space-y-0.5 overflow-y-auto font-mono text-xs" data-no-swipe>
    <p v-for="(m, i) in lines" :key="i" class="break-words">
      <span class="text-dimmed">{{ m.time }}</span>
      <span class="font-semibold text-primary"> {{ m.name }}</span>: {{ m.text }}
    </p>
  </div>
  <p v-else class="text-muted">
    No chat saved.
  </p>
</template>
