<script setup lang="ts">
import { refDebounced } from '@vueuse/core'

// Data as a tree you can fold open, with Copy and open or close all. Used for the raw details of
// an event and for report files. With `search`, a box keeps only the keys and values that match.
const props = withDefaults(defineProps<{ value: unknown, openDepth?: number, toolbar?: boolean, search?: boolean }>(), {
  openDepth: 1,
  toolbar: true,
  search: false
})
const { copy } = useShare()

const depth = ref(props.openDepth)
const gen = ref(0) // a new tree, so every node takes the new depth
function openAll(all: boolean) {
  depth.value = all ? 99 : props.openDepth
  gen.value++
}
const isTree = computed(() => props.value !== null && typeof props.value === 'object')

const query = ref('')
const q = refDebounced(computed(() => query.value.trim().toLowerCase()), 200)
// a key that matches keeps all of its value; otherwise only the parts below it that match
function prune(v: unknown, s: string): unknown {
  if (v === null || typeof v !== 'object') return String(v).toLowerCase().includes(s) ? v : undefined
  if (Array.isArray(v)) {
    const out = v.map(x => prune(x, s)).filter(x => x !== undefined)
    return out.length ? out : undefined
  }
  const out: Record<string, unknown> = {}
  for (const [k, x] of Object.entries(v as Record<string, unknown>)) {
    const got = k.toLowerCase().includes(s) ? x : prune(x, s)
    if (got !== undefined) out[k] = got
  }
  return Object.keys(out).length ? out : undefined
}
const shown = computed(() => (q.value ? prune(props.value, q.value) : props.value))
watch(q, s => openAll(!!s)) // matches are shown open
</script>

<template>
  <div class="min-w-0">
    <div v-if="toolbar && isTree" class="mb-1 flex flex-wrap items-center justify-end gap-1">
      <UInput
        v-if="search"
        v-model="query"
        icon="i-lucide-search"
        placeholder="Find a key or value"
        size="xs"
        class="mr-auto w-full sm:w-56"
        :ui="{ trailing: 'pe-1' }"
      >
        <template v-if="query" #trailing>
          <UButton icon="i-lucide-x" size="xs" color="neutral" variant="link" aria-label="Clear" @click="query = ''" />
        </template>
      </UInput>
      <UButton label="Open all" icon="i-lucide-chevrons-up-down" size="xs" color="neutral" variant="ghost" @click="openAll(true)" />
      <UButton label="Close" icon="i-lucide-chevrons-down-up" size="xs" color="neutral" variant="ghost" @click="openAll(false)" />
      <UButton label="Copy" icon="i-lucide-copy" size="xs" color="neutral" variant="ghost" @click="copy(JSON.stringify(value, null, 2))" />
    </div>
    <p v-if="q && shown === undefined" class="py-2 text-sm text-muted">
      Nothing matches "{{ query.trim() }}".
    </p>
    <div v-else class="overflow-x-auto">
      <JsonNode :key="gen" :value="shown" :open-depth="depth" />
    </div>
  </div>
</template>
