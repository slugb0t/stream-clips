<script setup lang="ts">
import type { ChannelStatus, Slots } from '~/utils/types'
import { compact, hoursMinutes } from '~/utils/text'

// Record a live streamer who is not recording: this stream gets a slot until it ends. When every
// slot is busy you pick which recording gives up its slot, or leave it to the app (the lowest
// priority stops, slots.stops). Live in a category they are not recorded in: that category is
// added to their list first.
const props = defineProps<{ channel: ChannelStatus | null, channels: ChannelStatus[], slots: Slots, now: number }>()
const emit = defineEmits<{ done: [] }>()
const open = defineModel<boolean>('open', { default: false })

const api = useApi()
const choice = ref('')
const busy = ref(false)
watch(open, (o) => {
  if (o) choice.value = ''
})

const byLogin = computed(() => Object.fromEntries(props.channels.map(c => [c.login, c])))
const full = computed(() => props.slots.used >= props.slots.max)
const other = computed(() => props.channel?.state === 'other_category')
function nameOf(login: string) {
  return byLogin.value[login]?.name || login
}
function line(c: ChannelStatus | undefined) {
  if (!c) return ''
  const since = c.profile?.live_since
  return [c.game, c.viewers ? `${compact(c.viewers)} viewers` : '', since ? `recording ${hoursMinutes(props.now - since)}` : '']
    .filter(Boolean).join(' · ')
}
const items = computed(() => [
  {
    value: '',
    label: 'Let the app pick',
    description: props.slots.stops
      ? `${nameOf(props.slots.stops)} stops: the lowest priority right now (Auto before Priority, then whoever has the most recorded time).`
      : 'Everyone recording was picked by you, so this stream waits for the next free slot.',
    avatar: '',
    priority: false
  },
  ...props.slots.recording.map(l => ({
    value: l,
    label: nameOf(l),
    description: line(byLogin.value[l]),
    avatar: byLogin.value[l]?.profile?.avatar || '',
    priority: !!byLogin.value[l]?.priority
  }))
])
const confirmLabel = computed(() => (full.value && choice.value ? `Record instead of ${nameOf(choice.value)}` : 'Record'))

async function go() {
  const c = props.channel
  if (!c) return
  busy.value = true
  const body: Record<string, string> = { action: 'record', login: c.login }
  if (full.value && choice.value) body.out = choice.value
  const res = await api.post<{ ok: boolean, message: string }>('/api/streamers', body)
  busy.value = false
  if (res?.ok) {
    api.done(res.message)
    open.value = false
    emit('done')
  }
}
</script>

<template>
  <UModal
    v-model:open="open"
    :title="channel ? (other ? `Record ${channel.name} in ${channel.game}?` : `Record ${channel.name} now?`) : 'Record'"
    :description="(other ? `${channel?.game} is added to their categories (take it out on the Streamers page). ` : '') + 'This stream gets a slot until it ends.'"
  >
    <template #body>
      <div v-if="channel" class="space-y-3 text-sm">
        <div class="flex items-center gap-3 rounded-lg bg-elevated/60 p-2">
          <UAvatar :src="channel.profile?.avatar || undefined" :alt="channel.name" size="md" />
          <div class="min-w-0">
            <p class="truncate font-semibold">
              {{ channel.name }}
            </p>
            <p class="truncate text-xs text-muted">
              {{ [channel.game, channel.viewers ? `${compact(channel.viewers)} viewers` : ''].filter(Boolean).join(' · ') }}
            </p>
          </div>
        </div>
        <UAlert
          v-if="!full"
          icon="i-lucide-circle-check"
          color="success"
          variant="subtle"
          :title="`A slot is free (${slots.used} of ${slots.max} in use), so no recording stops.`"
        />
        <template v-else>
          <p class="font-medium">
            All {{ slots.max }} slots are in use. Which recording gives up its slot?
          </p>
          <URadioGroup v-model="choice" :items="items" variant="card" :ui="{ fieldset: 'gap-2', item: 'p-3' }">
            <template #label="{ item }">
              <span class="flex items-center gap-2">
                <UAvatar v-if="item.value" :src="item.avatar || undefined" :alt="item.label" size="xs" />
                <UIcon v-else name="i-lucide-sparkles" class="size-4 text-primary" />
                <span class="font-semibold">{{ item.label }}</span>
                <UBadge v-if="item.priority" label="Priority" icon="i-lucide-star" color="warning" variant="subtle" size="sm" />
              </span>
            </template>
          </URadioGroup>
          <p class="text-xs text-muted">
            The one you pick stops until its stream ends, then gets its slot back as usual.
          </p>
        </template>
      </div>
    </template>
    <template #footer>
      <div class="flex w-full justify-end gap-2">
        <UButton color="neutral" variant="ghost" label="Cancel" @click="open = false" />
        <UButton color="error" icon="i-lucide-circle-dot" :label="confirmLabel" :loading="busy" @click="go" />
      </div>
    </template>
  </UModal>
</template>
