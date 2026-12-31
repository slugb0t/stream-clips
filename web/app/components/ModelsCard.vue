<script setup lang="ts">
import type { ModelServer, Models } from '~/utils/types'
import { ago } from '~/utils/text'

// Which model writes the captions and looks at clips: the servers clips knows, the one in use,
// and the switch between containers that share a GPU.
const api = useApi()
const confirm = useConfirm()
const { data, error, refresh, status } = await useFetch<Models>('/api/models', { lazy: true, server: false })
const busy = ref('')
const adding = ref(false)
const blank = () => ({ url: '', name: '', model: '', key: '', vision: false, plain: false })
const form = reactive(blank())

const moving = computed(() => data.value?.switch?.state === 'running')
let timer: ReturnType<typeof setInterval> | undefined
watch(moving, (on) => {
  clearInterval(timer)
  if (on) timer = setInterval(() => refresh(), 3000)
}, { immediate: true })
onBeforeUnmount(() => clearInterval(timer))

const items = computed(() => [
  { value: 'auto', label: 'First available', description: 'The first model in this list that is running and can do the job.' },
  ...(data.value?.servers ?? []).map(s => ({ value: s.id, label: `Only ${s.name}`, description: 'Clips waits while it is off.' }))
])
const STATE = {
  ready: { label: 'Ready', color: 'success' },
  loading: { label: 'Loading', color: 'warning' },
  away: { label: 'No answer', color: 'error' },
  off: { label: 'Off', color: 'neutral' }
} as const
const blind = computed(() => {
  const v = data.value
  if (!v?.using) return false
  const usable = v.servers.filter(s => s.state === 'ready' && (v.choice === 'auto' || v.choice === s.id))
  return !usable.some(s => s.vision)
})

async function act(what: string, body: Record<string, unknown>) {
  busy.value = what
  const res = await api.post<{ ok: boolean, message: string, models: Models }>('/api/models', body)
  busy.value = ''
  if (!res?.ok) return false
  api.done(res.message)
  data.value = res.models
  return true
}
async function start(s: ModelServer) {
  const others = (data.value?.servers ?? []).filter(o => o.switchable && o.id !== s.id && o.state !== 'off').map(o => o.name)
  const ok = await confirm({
    title: `Switch to ${s.name}?`,
    description: `${others.length ? `${others.join(' and ')} stops first, also for anything else that is using it. ` : ''}It takes a minute or two.${s.vision ? '' : ' This model cannot see images: automatic posts wait, because the nudity check needs a model that can.'}`,
    confirmLabel: 'Switch'
  })
  if (ok) await act(s.id, { action: 'switch', id: s.id })
}
async function drop(s: ModelServer) {
  if (await confirm({ title: `Remove ${s.name}?`, description: 'Clips forgets its address and key. The server itself is not touched.', confirmLabel: 'Remove', color: 'error' })) await act(s.id, { action: 'remove', id: s.id })
}
async function add() {
  const { plain, ...rest } = form
  if (await act('add', { action: 'add', ...rest, json_mode: plain ? 'object' : 'schema' })) {
    adding.value = false
    Object.assign(form, blank())
  }
}
</script>

<template>
  <div class="space-y-4">
    <LoadError v-if="error" :message="error.message" @retry="refresh()" />
    <USkeleton v-else-if="!data" class="h-32 rounded-xl" />
    <template v-else>
      <UAlert v-if="moving" color="info" variant="subtle" icon="i-lucide-loader-circle" :title="`Switching to ${data.switch!.name}`" :description="`${data.switch!.step}. Captions wait until it is done.`" :ui="{ icon: 'animate-spin' }" />
      <UAlert v-else-if="data.switch?.state === 'failed'" color="error" variant="subtle" icon="i-lucide-circle-alert" :title="`The switch to ${data.switch.name} failed ${ago(data.switch.at)}`" :description="data.switch.error" />
      <UAlert v-if="!moving && !data.using" color="warning" variant="subtle" icon="i-lucide-clock" title="No model is running for clips" description="Captions and automatic posts wait until one is." />
      <UAlert v-else-if="!moving && blind" color="warning" variant="subtle" icon="i-lucide-eye-off" title="This model cannot see images" description="Captions use the words only. Automatic posts wait, because the nudity check needs a model that can see." />

      <ul class="divide-y divide-default overflow-hidden rounded-xl border border-default">
        <li v-for="s in data.servers" :key="s.id" class="flex flex-wrap items-center gap-x-3 gap-y-2 p-3 text-sm">
          <div class="min-w-0 flex-1 basis-48">
            <p class="flex flex-wrap items-center gap-2 font-medium">
              {{ s.name }}
              <UBadge :label="STATE[s.state].label" :color="STATE[s.state].color" variant="subtle" size="sm" />
              <UBadge v-if="s.id === data.using" label="In use" color="primary" variant="subtle" size="sm" />
            </p>
            <p class="break-words text-xs text-muted">
              {{ s.model }}, {{ s.vision ? 'sees images' : 'text only' }}<template v-if="s.address">, {{ s.address }}</template>
            </p>
            <p v-if="s.problem" class="text-xs text-error">
              {{ s.problem }}
            </p>
          </div>
          <UButton v-if="s.switchable && s.state === 'off'" label="Switch to this" icon="i-lucide-power" color="neutral" variant="soft" size="sm" :loading="busy === s.id" :disabled="moving || !!busy" @click="start(s)" />
          <UButton v-if="s.source === 'added'" icon="i-lucide-trash-2" color="neutral" variant="ghost" size="sm" square :aria-label="`Remove ${s.name}`" :disabled="!!busy" @click="drop(s)" />
        </li>
      </ul>

      <UFormField label="Clips uses">
        <USelect :model-value="data.choice" :items="items" class="w-full sm:w-80" :disabled="!!busy" @update:model-value="v => act('choose', { action: 'choose', id: v })" />
      </UFormField>

      <div class="flex flex-wrap gap-2">
        <UButton :label="adding ? 'Cancel' : 'Add a model'" :icon="adding ? 'i-lucide-x' : 'i-lucide-plus'" color="neutral" variant="soft" size="sm" @click="adding = !adding" />
        <UButton label="Check again" icon="i-lucide-refresh-cw" color="neutral" variant="ghost" size="sm" :loading="status === 'pending'" @click="refresh()" />
      </div>
      <form v-if="adding" class="grid gap-4 rounded-xl border border-default p-4 sm:grid-cols-2" @submit.prevent="add">
        <UFormField label="Server address" description="llama.cpp or another OpenAI-compatible server on your own network" class="sm:col-span-2">
          <UInput v-model="form.url" placeholder="http://192.168.1.20:8080" class="w-full" required />
        </UFormField>
        <UFormField label="Name" hint="Optional"><UInput v-model="form.name" class="w-full" :maxlength="60" /></UFormField>
        <UFormField label="Model" hint="Optional" help="Empty: the server's first one"><UInput v-model="form.model" class="w-full" /></UFormField>
        <UFormField label="API key" hint="If it needs one"><UInput v-model="form.key" type="password" autocomplete="off" class="w-full" /></UFormField>
        <div class="space-y-3 self-end">
          <USwitch v-model="form.vision" label="It can see images" />
          <USwitch v-model="form.plain" label="It refuses JSON schemas" />
        </div>
        <UButton type="submit" label="Check and add" icon="i-lucide-plus" class="justify-self-start" :loading="busy === 'add'" :disabled="!form.url.trim()" />
      </form>
    </template>
  </div>
</template>
