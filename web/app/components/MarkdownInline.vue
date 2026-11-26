<script setup lang="ts">
import type { Inline } from '~/utils/markdown'

defineProps<{ parts: Inline[] }>()
</script>

<template>
  <template v-for="(x, i) in parts" :key="i">
    <strong v-if="x.t === 'bold'" class="font-semibold">{{ x.s }}</strong>
    <code v-else-if="x.t === 'code'" class="rounded bg-elevated px-1 py-0.5 font-mono text-[0.85em]">{{ x.s }}</code>
    <template v-else>{{ x.s }}</template>
  </template>
</template>
