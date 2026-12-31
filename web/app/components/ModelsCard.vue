<script setup lang="ts">
import type { ModelServer, Models } from '~/utils/types'
import { clock, modelIcon, switchSteps } from '~/utils/models'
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
const chosen = computed(() => data.value?.servers.find(s => s.id === data.value?.choice))

// While a switch runs: ask again every 2 seconds and let the clock tick in between.
const tick = ref(Date.now())
const fetchedAt = ref(Date.now())
watch(data, () => { fetchedAt.value = tick.value = Date.now() })
const elapsed = computed(() => {
  const sw = data.value?.switch
  return sw ? sw.now - sw.at + (tick.value - fetchedAt.value) / 1000 : 0
})
let timers: ReturnType<typeof setInterval>[] = []
const stopTimers = () => { timers.forEach(clearInterval); timers = [] }
watch(moving, (on, was) => {
  stopTimers()
  if (on) timers = [setInterval(() => refresh(), 2000), setInterval(() => { tick.value = Date.now() }, 1000)]
  else if (was && data.value?.switch?.state === 'done') api.done(`${data.value.switch.name} is running now`)
}, { immediate: true })
onBeforeUnmount(stopTimers)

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
/** Choosing a model that is off also starts it: a choice that only waits looks like nothing happened. */
async function pick(id: string) {
  const v = data.value
  if (!v || busy.value || moving.value) return
  const s = v.servers.find(o => o.id === id)
  if (!s) return void (v.choice !== 'auto' && await act('auto', { action: 'choose', id: 'auto' }))
  if (s.state !== 'off') return void (v.choice !== id && await act(id, { action: 'use', id }))
  const others = v.servers.filter(o => o.switchable && o.id !== id && o.state !== 'off').map(o => o.name)
  const ok = await confirm({
    title: `Switch to ${s.name}?`,
    description: `${others.length ? `${others.join(' and ')} stops first, also for anything else that is using it. ` : ''}It takes a minute or two.${s.vision ? '' : ' This model cannot see images: automatic posts wait, because the nudity check needs a model that can.'}`,
    confirmLabel: 'Switch'
  })
  if (ok) await act(id, { action: 'use', id })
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
      <div v-if="moving" class="space-y-3 rounded-xl border border-info/40 bg-info/10 p-4 text-sm" role="status">
        <div class="flex items-baseline justify-between gap-3">
          <p class="font-medium">
            Switching to {{ data.switch!.name }}
          </p>
          <p class="text-xs text-muted tabular-nums" aria-hidden="true">
            {{ clock(elapsed) }}<template v-if="data.switch!.usual_s">, last time {{ clock(data.switch!.usual_s) }}</template>
          </p>
        </div>
        <ol class="space-y-2">
          <li v-for="step in switchSteps(data.switch!)" :key="step.label" class="flex items-center gap-2" :class="step.state === 'next' ? 'text-dimmed' : ''">
            <UIcon v-if="step.state === 'done'" name="i-lucide-circle-check" class="size-4 shrink-0 text-success" />
            <UIcon v-else-if="step.state === 'failed'" name="i-lucide-circle-x" class="size-4 shrink-0 text-error" />
            <UIcon v-else-if="step.state === 'now'" name="i-lucide-loader-circle" class="size-4 shrink-0 animate-spin text-info" />
            <UIcon v-else name="i-lucide-circle" class="size-4 shrink-0" />
            {{ step.label }}
          </li>
        </ol>
        <p class="text-xs text-muted">
          Captions wait until it is done. You can leave this page.
        </p>
      </div>
      <UAlert v-else-if="data.switch?.state === 'failed'" color="error" variant="subtle" icon="i-lucide-circle-alert" :title="`The switch to ${data.switch.name} failed ${ago(data.switch.at)}`" :description="data.switch.error" />
      <UAlert
        v-if="!moving && !data.using" color="warning" variant="subtle" icon="i-lucide-clock"
        :title="chosen ? `Clips waits for ${chosen.name}` : 'No model is running for clips'"
        :description="chosen ? `You chose ${chosen.name}, and it is ${chosen.state === 'loading' ? 'still loading' : chosen.state === 'off' ? 'off' : 'not answering'}.` : 'Captions and automatic posts wait until one is. Pick one below to start it.'"
        :actions="chosen?.state === 'off' && chosen.switchable ? [{ label: `Start ${chosen.name}`, icon: 'i-lucide-power', color: 'warning', variant: 'solid', onClick: () => pick(chosen!.id) }] : []"
      />
      <UAlert v-else-if="!moving && blind" color="warning" variant="subtle" icon="i-lucide-eye-off" title="This model cannot see images" description="Captions use the words only. Automatic posts wait, because the nudity check needs a model that can see." />

      <ul class="divide-y divide-default overflow-hidden rounded-xl border border-default" aria-label="Model clips uses">
        <li>
          <button type="button" class="flex w-full items-center gap-3 p-3 text-left text-sm transition-colors enabled:cursor-pointer enabled:hover:bg-elevated/50 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-primary" :aria-pressed="data.choice === 'auto'" :disabled="moving || !!busy" @click="pick('auto')">
            <span class="grid size-9 shrink-0 place-items-center rounded-lg bg-elevated"><UIcon name="i-lucide-wand-sparkles" class="size-5" /></span>
            <span class="min-w-0 flex-1">
              <span class="block font-medium">Automatic</span>
              <span class="block text-xs text-muted">Whichever model below is running, the first one if several are</span>
            </span>
            <UIcon :name="busy === 'auto' ? 'i-lucide-loader-circle' : data.choice === 'auto' ? 'i-lucide-circle-check' : 'i-lucide-circle'" class="size-5 shrink-0" :class="[data.choice === 'auto' ? 'text-primary' : 'text-dimmed', busy === 'auto' && 'animate-spin']" />
          </button>
        </li>
        <li v-for="s in data.servers" :key="s.id" class="flex items-center">
          <button type="button" class="flex min-w-0 flex-1 items-center gap-3 p-3 text-left text-sm transition-colors enabled:cursor-pointer enabled:hover:bg-elevated/50 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-primary" :aria-pressed="data.choice === s.id" :disabled="moving || !!busy" @click="pick(s.id)">
            <span class="grid size-9 shrink-0 place-items-center rounded-lg bg-elevated"><UIcon :name="modelIcon(s.model, s.name)" class="size-5" /></span>
            <span class="min-w-0 flex-1">
              <span class="flex flex-wrap items-center gap-2 font-medium">
                {{ s.name }}
                <UBadge :label="STATE[s.state].label" :color="STATE[s.state].color" variant="subtle" size="sm" />
                <UBadge v-if="s.id === data.using" label="In use" color="primary" variant="subtle" size="sm" />
              </span>
              <span class="block break-words text-xs text-muted">
                {{ s.model }}, {{ s.vision ? 'sees images' : 'text only' }}<template v-if="s.address">, {{ s.address }}</template>
              </span>
              <span v-if="s.problem && !moving" class="block text-xs text-error">{{ s.problem }}</span>
              <span v-else-if="s.state === 'off' && s.switchable && !moving" class="block text-xs text-muted">Choose it to start it</span>
            </span>
            <UIcon :name="busy === s.id ? 'i-lucide-loader-circle' : data.choice === s.id ? 'i-lucide-circle-check' : 'i-lucide-circle'" class="size-5 shrink-0" :class="[data.choice === s.id ? 'text-primary' : 'text-dimmed', busy === s.id && 'animate-spin']" />
          </button>
          <UButton v-if="s.source === 'added'" icon="i-lucide-trash-2" color="neutral" variant="ghost" size="sm" square class="mr-2" :aria-label="`Remove ${s.name}`" :disabled="moving || !!busy" @click="drop(s)" />
        </li>
      </ul>
      <p class="text-xs text-muted">
        This list comes from clips.toml on the server and from the models you add here. Clips does not search your network for others.
      </p>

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
