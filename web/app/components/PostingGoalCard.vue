<script setup lang="ts">
import type { PostingGoal } from '~/utils/types'

const props = defineProps<{ value: PostingGoal, automaticOn: boolean }>()
const emit = defineEmits<{ saved: [value: PostingGoal] }>()
const api = useApi()
const form = reactive({ enabled: true, min: 2, max: 4, autopick: true })
const saving = ref(false)
watch(() => props.value, v => Object.assign(form, { enabled: v.enabled, min: v.min, max: v.max, autopick: v.autopick }), { immediate: true })
const valid = computed(() => Number.isInteger(form.min) && Number.isInteger(form.max) && form.min >= 1 && form.max >= form.min && form.max <= props.value.limit)
const dirty = computed(() => (['enabled', 'min', 'max', 'autopick'] as const).some(key => form[key] !== props.value[key]))

async function save() {
  saving.value = true
  try {
    const res = await api.post<{ ok: boolean, message: string, goal: PostingGoal }>('/api/settings', { action: 'goal', ...form })
    if (res?.ok) {
      emit('saved', res.goal)
      api.done(res.message)
    }
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <section class="space-y-4 rounded-xl border border-default bg-elevated/40 p-4">
    <div class="flex items-center gap-4">
      <div class="min-w-0 flex-1">
        <h2 id="daily-goal-label" class="font-display text-sm font-bold">Daily posting goal</h2>
        <p class="mt-1 text-sm text-muted">A target for your posting plan. It does not turn on publishing.</p>
      </div>
      <USwitch v-model="form.enabled" aria-labelledby="daily-goal-label" />
    </div>
    <template v-if="form.enabled">
      <div class="grid grid-cols-2 gap-4">
        <UFormField label="Minimum per day">
          <UInputNumber v-model="form.min" :min="1" :max="value.limit" class="w-full" aria-label="Minimum posts per day" />
        </UFormField>
        <UFormField label="Maximum goal">
          <UInputNumber v-model="form.max" :min="form.min" :max="value.limit" class="w-full" aria-label="Maximum daily goal" />
        </UFormField>
      </div>
      <p class="text-sm text-muted">Up to {{ value.limit }} configured daily slots. This is a planning target, not a publishing limit.</p>
      <UCheckbox v-model="form.autopick" label="Fill the minimum with the best drafts automatically" />
    </template>
    <p v-else class="text-sm text-muted">No daily target or regular automatic picks. You can still approve and post clips at your own pace.</p>
    <p v-if="automaticOn" class="text-sm text-muted">Posting while away is active. Its own daily schedule takes priority until you turn it off below.</p>
    <p v-if="!valid" class="text-sm text-error">Choose whole numbers between 1 and {{ value.limit }}, with the minimum no greater than the maximum.</p>
    <div v-if="dirty" class="flex justify-end gap-2">
      <UButton label="Cancel" color="neutral" variant="ghost" @click="Object.assign(form, value)" />
      <UButton label="Save goal" :loading="saving" :disabled="!valid" @click="save" />
    </div>
  </section>
</template>
