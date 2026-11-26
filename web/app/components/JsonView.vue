<script setup lang="ts">
// Data as a tree you can fold open, with Copy and open or close all. Used for the raw details of
// an event and for report files.
const props = withDefaults(defineProps<{ value: unknown, openDepth?: number, toolbar?: boolean }>(), { openDepth: 1, toolbar: true })
const { copy } = useShare()

const depth = ref(props.openDepth)
const gen = ref(0) // a new tree, so every node takes the new depth
function openAll(all: boolean) {
  depth.value = all ? 99 : props.openDepth
  gen.value++
}
const isTree = computed(() => props.value !== null && typeof props.value === 'object')
</script>

<template>
  <div class="min-w-0">
    <div v-if="toolbar && isTree" class="mb-1 flex flex-wrap justify-end gap-1">
      <UButton label="Open all" icon="i-lucide-chevrons-up-down" size="xs" color="neutral" variant="ghost" @click="openAll(true)" />
      <UButton label="Close" icon="i-lucide-chevrons-down-up" size="xs" color="neutral" variant="ghost" @click="openAll(false)" />
      <UButton label="Copy" icon="i-lucide-copy" size="xs" color="neutral" variant="ghost" @click="copy(JSON.stringify(value, null, 2))" />
    </div>
    <div class="overflow-x-auto">
      <JsonNode :key="gen" :value="value" :open-depth="depth" />
    </div>
  </div>
</template>
