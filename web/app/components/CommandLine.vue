<script setup lang="ts">
// A shell command to run on the server, with a copy button. On a narrow screen it wraps between
// words only, so `clips-monitor` never splits at its hyphen.
const props = defineProps<{ command: string }>()
const words = computed(() => props.command.split(' '))
const { copy } = useShare()
</script>

<template>
  <div class="flex items-start gap-2 rounded-lg border border-default bg-default/70 py-1 pr-1 pl-3">
    <code class="min-w-0 flex-1 py-1 font-mono text-xs break-words"><span class="text-dimmed select-none">$ </span><template v-for="(w, i) in words" :key="i"><span class="whitespace-nowrap">{{ w }}</span>{{ i < words.length - 1 ? ' ' : '' }}</template></code>
    <UButton icon="i-lucide-copy" color="neutral" variant="ghost" size="xs" square aria-label="Copy the command" @click="copy(command)" />
  </div>
</template>
