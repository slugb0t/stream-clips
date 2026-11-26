<script setup lang="ts">
import type { Autopost } from '~/utils/types'
import { ago, dayTime } from '~/utils/text'

// Posting while away: when the owner makes no posting decision for a while (or always), the
// day's picks go out on Instagram and Facebook at their slot by themselves.
const props = defineProps<{ value: Autopost }>()
const emit = defineEmits<{ saved: [value: Autopost] }>()
const api = useApi()

const form = reactive({ mode: 'off' as Autopost['mode'], per_day: 3, pick_at: '10:00', away_after_h: 24, platforms: [] as string[] })
const editing = ref(false)
const saving = ref(false)

function reset() {
  const v = props.value
  Object.assign(form, { mode: v.mode, per_day: v.per_day, pick_at: v.pick_at, away_after_h: v.away_after_h, platforms: [...v.platforms] })
}
watch(() => props.value, reset, { immediate: true })

const modeItems = computed(() => [
  { value: 'off', label: 'Off', description: 'Only what you publish yourself goes out.' },
  { value: 'away', label: 'When I\'m away', description: `After ${form.away_after_h} h without a decision from you.` },
  { value: 'always', label: 'Always', description: 'Every day, from now on.' },
])
const platformItems = computed(() => props.value.connected.map(c => ({ value: c.key, label: c.ready ? c.label : `${c.label} (not connected)`, disabled: !c.ready })))
const names = (keys: string[]) => props.value.connected.filter(c => keys.includes(c.key)).map(c => c.label).join(' and ')

const dirty = computed(() => {
  const v = props.value
  return form.mode !== v.mode || form.per_day !== v.per_day || form.pick_at !== v.pick_at
    || form.away_after_h !== v.away_after_h || [...form.platforms].sort().join() !== [...v.platforms].sort().join()
})

const badge = computed(() => {
  const v = props.value
  if (v.mode === 'off') return { label: 'Off', color: 'neutral' as const }
  if (v.on) return { label: 'On now', color: 'success' as const }
  return { label: 'Waiting', color: 'warning' as const }
})

const summary = computed(() => {
  const v = props.value
  const what = `${v.per_day} clip${v.per_day === 1 ? '' : 's'} a day, picked at ${v.pick_at}, go out on ${names(v.platforms)} at their slot`
  const last = v.last_decision ? `your last decision was ${ago(v.last_decision)}` : 'no decision from you yet'
  if (v.mode === 'off') return 'Nothing posts by itself: only Publish now on a clip, or what you post by hand.'
  if (v.mode === 'always') return `On: ${what}.`
  if (v.on) return `You count as away (${last}): ${what}. It stops at your next decision.`
  return `You're here (${last}). With no decision by ${dayTime(v.away_at)}, ${what}.`
})

async function save() {
  saving.value = true
  const res = await api.post<{ ok: boolean, message: string, autopost: Autopost }>('/api/autopost', { ...form })
  saving.value = false
  if (res?.ok) {
    api.done('Posting while away saved')
    editing.value = false
    emit('saved', res.autopost)
  }
}

function cancel() {
  reset()
  editing.value = false
}
</script>

<template>
  <section class="space-y-3 rounded-xl border border-default bg-elevated/40 p-4">
    <div class="flex items-center gap-2">
      <UIcon name="i-lucide-plane" class="size-4 text-muted" />
      <h2 class="flex-1 text-sm font-semibold">
        Posting while away
      </h2>
      <UBadge :label="badge.label" :color="badge.color" variant="subtle" size="sm" />
      <UButton v-if="!editing" label="Change" icon="i-lucide-settings-2" size="xs" color="neutral" variant="soft" @click="editing = true" />
    </div>
    <p class="text-sm text-muted">
      {{ summary }}
    </p>

    <div v-if="editing" class="space-y-4 border-t border-default pt-3">
      <URadioGroup v-model="form.mode" :items="modeItems" variant="card" orientation="horizontal" :ui="{ fieldset: 'grid gap-2 sm:grid-cols-3', item: 'p-3' }" />
      <template v-if="form.mode !== 'off'">
        <div class="grid grid-cols-2 gap-3 sm:grid-cols-3">
          <UFormField label="Clips per day" :description="`Up to ${value.max_slots}, one per slot`">
            <UInputNumber v-model="form.per_day" :min="1" :max="value.max_slots" class="w-full" />
          </UFormField>
          <UFormField label="Pick at" description="Before the first slot you want filled">
            <UInput v-model="form.pick_at" type="time" class="w-full" />
          </UFormField>
          <UFormField v-if="form.mode === 'away'" label="Away after (hours)" description="Without a decision">
            <UInputNumber v-model="form.away_after_h" :min="2" :max="168" class="w-full" />
          </UFormField>
        </div>
        <UFormField label="Post on">
          <UCheckboxGroup v-model="form.platforms" :items="platformItems" orientation="horizontal" />
        </UFormField>
        <p class="text-xs text-muted">
          A decision is approving, rejecting or marking Done a clip, or pressing Publish now; just looking does not count.
          Picks while it is on take the best drafts of the last day and a half, different streamers first, and skip clips
          with a slur in the audio, chat spikes from a raid or gift bomb, and clips whose video is gone. TikTok stays manual.
        </p>
      </template>
      <div class="flex justify-end gap-2">
        <UButton label="Cancel" color="neutral" variant="ghost" @click="cancel" />
        <UButton label="Save" icon="i-lucide-check" :loading="saving" :disabled="!dirty || (form.mode !== 'off' && !form.platforms.length)" @click="save" />
      </div>
    </div>
  </section>
</template>
