<script setup lang="ts">
import type { Autopost } from '~/utils/types'
import { ago, dayTime } from '~/utils/text'

// Posting while away (Settings page): when the owner makes no posting decision for a while (or
// always), the day's picks go out on Instagram and Facebook by themselves, each clip at its
// own time.
const props = defineProps<{ value: Autopost }>()
const emit = defineEmits<{ saved: [value: Autopost] }>()
const api = useApi()

const form = reactive({ mode: 'off' as Autopost['mode'], pick_at: '10:00', away_after_h: 24, platforms: [] as string[], times: [] as string[] })
const saving = ref(false)

function reset() {
  const v = props.value
  Object.assign(form, { mode: v.mode, pick_at: v.pick_at, away_after_h: v.away_after_h, platforms: [...v.platforms], times: [...v.times] })
}
watch(() => props.value, reset, { immediate: true })

const toMin = (hm: string) => Number(hm.slice(0, 2)) * 60 + Number(hm.slice(3, 5))
const toHm = (m: number) => `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`
const sorted = computed(() => [...form.times].filter(t => /^\d{2}:\d{2}$/.test(t)).sort())
const gap = computed(() => props.value.gap_min)

// a time for one more clip: a usual slot that fits, else one gap after the last
function suggest(): string {
  const fits = (s: string) => s > form.pick_at && sorted.value.every(t => Math.abs(toMin(t) - toMin(s)) >= gap.value)
  const usual = props.value.slots.find(fits)
  if (usual) return usual
  const last = sorted.value.at(-1) ?? form.pick_at
  return toHm(Math.min(toMin(last) + Math.max(gap.value, 60), 23 * 60 + 30))
}
function addTime() {
  form.times = [...form.times, suggest()].sort()
}
function removeTime(i: number) {
  form.times = form.times.filter((_, j) => j !== i)
}
function tidy() {
  form.times = [...form.times].sort()
}

// what the server would refuse, shown before saving
const problem = computed(() => {
  if (form.mode === 'off') return ''
  const t = sorted.value
  if (!t.length) return 'Add a time for at least one clip.'
  if (t.length !== form.times.length) return 'Every time is HH:MM.'
  if (new Set(t).size !== t.length) return 'Each clip needs its own time.'
  for (let i = 1; i < t.length; i++) {
    if (toMin(t[i]!) - toMin(t[i - 1]!) < gap.value) return `${t[i - 1]} and ${t[i]} are closer than ${gap.value} minutes, the least time between automatic posts.`
  }
  if (form.pick_at >= t[0]!) return `Pick before the first post (${t[0]}).`
  if (!form.platforms.length) return 'Choose Instagram, Facebook or both.'
  return ''
})

const modeItems = computed(() => [
  { value: 'off', label: 'Off', description: 'Only what you publish yourself goes out.' },
  { value: 'away', label: 'When I\'m away', description: `After ${form.away_after_h} h without a decision from you.` },
  { value: 'always', label: 'Always', description: 'Every day, from now on.' }
])
const platformItems = computed(() => props.value.connected.map(c => ({ value: c.key, label: c.ready ? c.label : `${c.label} (not connected)`, disabled: !c.ready })))
const names = (keys: string[]) => props.value.connected.filter(c => keys.includes(c.key)).map(c => c.label).join(' and ')
const list = (xs: string[]) => (xs.length < 2 ? xs.join('') : `${xs.slice(0, -1).join(', ')} and ${xs.at(-1)}`)

const dirty = computed(() => {
  const v = props.value
  return form.mode !== v.mode || form.pick_at !== v.pick_at || form.away_after_h !== v.away_after_h
    || [...form.platforms].sort().join() !== [...v.platforms].sort().join() || sorted.value.join() !== v.times.join()
})

const badge = computed(() => {
  const v = props.value
  if (v.mode === 'off') return { label: 'Off', color: 'neutral' as const }
  if (v.on) return { label: 'On now', color: 'success' as const }
  return { label: 'Waiting', color: 'warning' as const }
})

const summary = computed(() => {
  const v = props.value
  const n = v.times.length
  const what = `${n} clip${n === 1 ? '' : 's'} a day, picked at ${v.pick_at}, go out on ${names(v.platforms)} at ${list(v.times)}`
  const last = v.last_decision ? `your last decision was ${ago(v.last_decision)}` : 'no decision from you yet'
  if (v.mode === 'off') {
    const scheduled = v.connected.filter(c => c.ready && v.modes[c.key] && v.modes[c.key] !== 'off').map(c => c.label)
    return scheduled.length ? `Posting while away is off. ${scheduled.join(' and ')} still follow the publishing schedule set on the server.` : 'Nothing posts by itself: only Publish now on a clip, or what you post by hand.'
  }
  if (v.mode === 'always') return `On: ${what}.`
  if (v.on) return `You count as away (${last}): ${what}. It stops at your next decision.`
  return `You're here (${last}). With no decision by ${dayTime(v.away_at)}, ${what}.`
})

async function save() {
  saving.value = true
  const body = { ...form, times: sorted.value, per_day: sorted.value.length || props.value.per_day }
  const res = await api.post<{ ok: boolean, message: string, autopost: Autopost }>('/api/autopost', body)
  saving.value = false
  if (res?.ok) {
    api.done('Posting while away saved')
    emit('saved', res.autopost)
  }
}
</script>

<template>
  <section class="space-y-4 rounded-xl border border-default bg-elevated/40 p-4">
    <div class="flex items-center gap-2">
      <UIcon name="i-lucide-plane" class="size-4 text-muted" />
      <h2 class="flex-1 text-sm font-semibold">
        Posting while away
      </h2>
      <UBadge :label="badge.label" :color="badge.color" variant="subtle" size="sm" />
    </div>
    <p class="text-sm text-muted">
      {{ summary }}
    </p>

    <URadioGroup v-model="form.mode" :items="modeItems" variant="card" orientation="horizontal" :ui="{ fieldset: 'grid gap-2 sm:grid-cols-3', item: 'p-3' }" />

    <template v-if="form.mode !== 'off'">
      <div class="space-y-2">
        <p class="text-sm font-medium">
          Your day
        </p>
        <DayTimeline :pick="form.pick_at" :times="form.times" />
        <p class="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted">
          <span class="inline-flex items-center gap-1"><UIcon name="i-lucide-wand-sparkles" class="size-3.5 text-warning" /> the best drafts are picked</span>
          <span class="inline-flex items-center gap-1"><span class="size-2.5 rounded-full bg-primary" /> a clip goes out</span>
        </p>
      </div>

      <div class="grid gap-4 sm:grid-cols-2">
        <UFormField label="Posting times" :description="`One per clip, at least ${gap} minutes apart`">
          <div class="space-y-2">
            <div v-for="(t, i) in form.times" :key="i" class="flex items-center gap-2">
              <span class="flex size-6 shrink-0 items-center justify-center rounded-full bg-primary/15 text-[11px] font-bold text-primary">{{ i + 1 }}</span>
              <UInput v-model="form.times[i]" type="time" class="min-w-0 flex-1" :aria-label="`Clip ${i + 1} posting time`" @change="tidy" />
              <UButton icon="i-lucide-x" color="neutral" variant="ghost" size="sm" square :disabled="form.times.length < 2" :aria-label="`Remove clip ${i + 1}`" @click="removeTime(i)" />
            </div>
            <UButton
              label="Add a clip"
              icon="i-lucide-plus"
              color="neutral"
              variant="soft"
              size="sm"
              :disabled="form.times.length >= value.max_per_day"
              @click="addTime"
            />
          </div>
        </UFormField>
        <div class="space-y-4">
          <UFormField label="Pick at" description="Before the first post">
            <UInput v-model="form.pick_at" type="time" class="w-full" />
          </UFormField>
          <UFormField v-if="form.mode === 'away'" label="Away after (hours)" description="Without a decision from you">
            <UInputNumber v-model="form.away_after_h" :min="2" :max="168" class="w-full" />
          </UFormField>
          <UFormField label="Post on">
            <UCheckboxGroup v-model="form.platforms" :items="platformItems" orientation="horizontal" />
          </UFormField>
        </div>
      </div>
      <p class="text-xs text-muted">
        A decision is approving, rejecting or marking Done a clip, or pressing Publish now; just looking does not count.
        Picks while it is on take the best drafts of the last day and a half, different streamers first, and skip clips
        with a slur in the audio, chat spikes from a raid or gift bomb, and clips whose video is gone. Each pick is also
        checked for nudity: unless the whole clip looks clear, it is held for you. TikTok stays manual.
        <template v-if="form.mode === 'away'">
          While you are here, clips you approve get the usual times ({{ list(value.slots) }}).
        </template>
        <template v-else>
          Clips you approve get these times too.
        </template>
      </p>
    </template>

    <UAlert v-if="dirty && problem" color="warning" variant="subtle" icon="i-lucide-triangle-alert" :description="problem" />
    <div v-if="dirty" class="flex justify-end gap-2">
      <UButton label="Undo changes" color="neutral" variant="ghost" @click="reset" />
      <UButton label="Save" icon="i-lucide-check" :loading="saving" :disabled="!!problem" @click="save" />
    </div>
  </section>
</template>
