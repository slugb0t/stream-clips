<script setup lang="ts">
import type { Tag } from '~/utils/types'

defineProps<{ good: Tag[], bad: Tag[] }>()
const model = defineModel<string[]>({ default: () => [] })

function toggle(key: string) {
  model.value = model.value.includes(key) ? model.value.filter(k => k !== key) : [...model.value, key]
}
</script>

<template>
  <div class="space-y-3">
    <div>
      <p class="mb-1.5 text-xs font-semibold uppercase tracking-wide text-success">
        Good
      </p>
      <div class="flex flex-wrap gap-1.5">
        <UButton
          v-for="t in good"
          :key="t.key"
          size="sm"
          :color="model.includes(t.key) ? 'success' : 'neutral'"
          :variant="model.includes(t.key) ? 'solid' : 'outline'"
          :icon="model.includes(t.key) ? 'i-lucide-check' : undefined"
          :label="t.label"
          @click="toggle(t.key)"
        />
      </div>
    </div>
    <div>
      <p class="mb-1.5 text-xs font-semibold uppercase tracking-wide text-error">
        Bad
      </p>
      <div class="flex flex-wrap gap-1.5">
        <UButton
          v-for="t in bad"
          :key="t.key"
          size="sm"
          :color="model.includes(t.key) ? 'error' : 'neutral'"
          :variant="model.includes(t.key) ? 'solid' : 'outline'"
          :icon="model.includes(t.key) ? 'i-lucide-check' : undefined"
          :label="t.label"
          @click="toggle(t.key)"
        />
      </div>
    </div>
  </div>
</template>
