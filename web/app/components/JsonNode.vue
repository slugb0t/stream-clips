<script setup lang="ts">
import { dayTime } from '~/utils/text'

// One key and value of JsonView: objects and arrays fold open and shut, long lists show 100 at a
// time, and numbers that look like a Unix time also show the date they mean.
const props = withDefaults(defineProps<{ value: unknown, name?: string | number, depth?: number, openDepth?: number }>(), {
  name: undefined, depth: 0, openDepth: 1
})

const LIMIT = 100
const isObj = computed(() => props.value !== null && typeof props.value === 'object')
const isArr = computed(() => Array.isArray(props.value))
const entries = computed<[string | number, unknown][]>(() => {
  if (!isObj.value) return []
  return isArr.value ? (props.value as unknown[]).map((v, i) => [i, v]) : Object.entries(props.value as Record<string, unknown>)
})
const open = ref(props.depth < props.openDepth)
const size = computed(() => (isArr.value ? `[${entries.value.length}]` : `{ ${entries.value.length} }`))
const shown = ref(LIMIT)
const full = ref(false)

function short(v: unknown): string {
  if (v === null) return 'null'
  if (Array.isArray(v)) return `[${v.length}]`
  if (typeof v === 'object') return '{...}'
  if (typeof v === 'string') return JSON.stringify(v.length > 24 ? `${v.slice(0, 24)}...` : v)
  return String(v)
}
/** "{ id, ratio, flags }" or "[3, 4, 5]" next to a closed object or array */
const preview = computed(() => {
  const e = entries.value.slice(0, 4)
  const more = entries.value.length > 4 ? ', ...' : ''
  return isArr.value ? `${e.map(([, v]) => short(v)).join(', ')}${more}` : `${e.map(([k, v]) => `${k}: ${short(v)}`).join(', ')}${more}`
})

const STR_MAX = 280
const text = computed(() => {
  const v = props.value
  if (typeof v === 'string') return JSON.stringify(!full.value && v.length > STR_MAX ? `${v.slice(0, STR_MAX)}...` : v)
  return v === undefined ? 'undefined' : String(v)
})
const color = computed(() => {
  const v = props.value
  if (typeof v === 'string') return 'text-success'
  if (typeof v === 'number') return 'text-info'
  if (typeof v === 'boolean') return 'text-warning'
  return 'text-dimmed'
})
// 2020-09 to 2036: a seconds timestamp, as the server stores times
const when = computed(() => (typeof props.value === 'number' && props.value > 1.6e9 && props.value < 2.1e9 ? dayTime(props.value) : ''))
</script>

<template>
  <div class="font-mono text-xs leading-5">
    <template v-if="isObj">
      <button
        type="button"
        class="-mx-1 flex max-w-full items-center gap-1 rounded px-1 text-left hover:bg-elevated"
        :aria-expanded="open"
        @click="open = !open"
      >
        <UIcon name="i-lucide-chevron-right" class="size-3 shrink-0 text-dimmed transition-transform" :class="open && 'rotate-90'" />
        <span v-if="name !== undefined" class="shrink-0 text-highlighted">{{ name }}<span class="text-dimmed">:</span></span>
        <span class="shrink-0 text-dimmed">{{ size }}</span>
        <span v-if="!open && entries.length" class="min-w-0 truncate text-muted">{{ preview }}</span>
      </button>
      <div v-if="open" class="ml-1.5 border-l border-default pl-3">
        <JsonNode
          v-for="[k, v] in entries.slice(0, shown)"
          :key="k"
          :name="k"
          :value="v"
          :depth="depth + 1"
          :open-depth="openDepth"
        />
        <button
          v-if="entries.length > shown"
          type="button"
          class="text-primary hover:underline"
          @click="shown += LIMIT"
        >
          Show {{ Math.min(LIMIT, entries.length - shown) }} more of {{ entries.length - shown }}
        </button>
        <span v-if="!entries.length" class="text-dimmed">empty</span>
      </div>
    </template>
    <div v-else class="flex gap-1 pl-4">
      <span v-if="name !== undefined" class="shrink-0 text-highlighted">{{ name }}<span class="text-dimmed">:</span></span>
      <span class="min-w-0 break-all" :class="color">
        {{ text }}
        <span v-if="when" class="text-dimmed">({{ when }})</span>
        <button
          v-if="typeof value === 'string' && value.length > STR_MAX"
          type="button"
          class="text-primary hover:underline"
          @click="full = !full"
        >{{ full ? 'less' : `all ${value.length} characters` }}</button>
      </span>
    </div>
  </div>
</template>
