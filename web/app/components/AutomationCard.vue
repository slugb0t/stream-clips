<script setup lang="ts">
import type { Automation } from '~/utils/types'

const props = defineProps<{ value: Automation, detailed?: boolean, setupDone?: boolean, embedded?: boolean }>()
const emit = defineEmits<{ saved: [value: Automation] }>()
const api = useApi()
const busy = ref(false)
const stages = [
  { key: 'recording', label: 'Recording', text: 'Capture live streamers and import Twitch top clips.' },
  { key: 'processing', label: 'Clip processing', text: 'Extract, transcribe, render, and apply video edits.' },
  { key: 'drafting', label: 'Caption drafts and picks', text: 'Draft post text and fill the posting plan.' },
  { key: 'publishing', label: 'Publishing', text: 'Allow queued and scheduled Instagram and Facebook uploads.' },
  { key: 'discovery', label: 'Streamer discovery', text: 'Sample Twitch and refresh streamer suggestions.' }
] as const
const active = computed(() => stages.filter(s => props.value[s.key]).length)

async function save(changes: Partial<Automation>) {
  busy.value = true
  try {
    const res = await api.post<{ ok: boolean, message: string, automation: Automation }>('/api/automation', changes)
    if (res?.ok) {
      emit('saved', res.automation)
      api.done(res.message)
    }
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section :class="embedded ? 'space-y-3' : 'space-y-3 rounded-xl border border-default bg-elevated/40 p-4'">
    <div class="flex flex-wrap items-center gap-3">
      <div class="min-w-0 flex-1">
        <h2 v-if="!embedded" class="font-display text-sm font-bold">Automation</h2>
        <p class="mt-1 text-sm text-muted">
          {{ !value.enabled ? 'Paused. Your stage settings are kept.' : !active ? 'On, with all stages paused.' : !value.recording ? 'On. Recording is paused.' : !detailed && setupDone === false ? 'On. Recording starts when setup is complete and a watched streamer is eligible.' : `${active} of ${stages.length} stages on.` }}
        </p>
      </div>
      <UButton
        :label="value.enabled ? 'Pause all' : 'Start automation'"
        :icon="value.enabled ? 'i-lucide-pause' : 'i-lucide-play'"
        :color="value.enabled ? 'neutral' : 'primary'"
        :variant="value.enabled ? 'outline' : 'solid'"
        :loading="busy"
        @click="save({ enabled: !value.enabled })"
      />
    </div>
    <p class="text-xs text-muted">
      Pause stops new jobs; active renders or uploads may finish. Recording stops at its next check.
      Storage retention and service health checks continue.
    </p>
    <div v-if="detailed" class="divide-y divide-default border-t border-default">
      <div v-for="stage in stages" :key="stage.key" class="flex items-center gap-4 py-3">
        <div class="min-w-0 flex-1">
          <p :id="`automation-${stage.key}`" class="text-sm font-medium">{{ stage.label }}</p>
          <p class="text-sm text-muted">{{ stage.text }}</p>
        </div>
        <USwitch :model-value="value[stage.key]" :disabled="busy" :aria-labelledby="`automation-${stage.key}`" @update:model-value="save({ [stage.key]: $event })" />
      </div>
      <p class="pt-3 text-sm text-muted">Stage choices apply while the master control is on. Publishing also needs a connected account and platform publishing enabled.</p>
    </div>
    <UButton v-else to="/settings#automation" label="Manage each stage" color="neutral" variant="link" :padded="false" size="sm" />
  </section>
</template>
