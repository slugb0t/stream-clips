<script setup lang="ts">
import { useMediaQuery } from '@vueuse/core'
import type { ClipResults, PostDetail, ReadResult, StatRead } from '~/utils/types'
import { errorText } from '~/utils/text'
import { toJpeg } from '~/utils/image'

// Add how a posted clip did: pick screenshots (the caption model reads the numbers, one platform
// per screenshot) and/or type them, check, then save. Numbers may be written as shown: 12.3K.
const props = defineProps<{ clipId: string, results: ClipResults }>()
const open = defineModel<boolean>('open', { required: true })
const emit = defineEmits<{ update: [post: PostDetail] }>()

const api = useApi()
const wide = useMediaQuery('(min-width: 1024px)')
const FIELDS = [
  { key: 'views', label: 'Views' },
  { key: 'likes', label: 'Likes' },
  { key: 'comments', label: 'Comments' },
  { key: 'shares', label: 'Shares' },
  { key: 'reposts', label: 'Reposts' },
  { key: 'saves', label: 'Saves' }
] as const
const EXTRA = [
  { key: 'avg_watch_s', label: 'Average watch time', placeholder: '7.3s or 0:07' },
  { key: 'full_watch_pct', label: 'Watched to the end', placeholder: '23.4%' }
] as const
type Key = typeof FIELDS[number]['key'] | typeof EXTRA[number]['key']
type Entry = Record<Key, string> & { read_id: number | null }

const shown = ref<string[]>([])
const entries = reactive<Record<string, Entry>>({})
const postedDay = ref('')
const uploading = ref(0)
const uploadError = ref('')
const saving = ref(false)
const reads = ref<StatRead[]>([])
const applied = new Set<number>()
const fileInput = ref<HTMLInputElement | null>(null)
let timer: ReturnType<typeof setInterval> | null = null

const labels = computed(() => Object.fromEntries(props.results.platforms.map(p => [p.key, p.label])))
const hidden = computed(() => props.results.platforms.filter(p => !shown.value.includes(p.key)))
const waiting = computed(() => reads.value.filter(r => r.status === 'queued' || r.status === 'reading'))
const unplaced = computed(() => reads.value.filter(r => r.status === 'done' && !applied.has(r.id) && !r.result.platform))
const failed = computed(() => reads.value.filter(r => r.status === 'failed'))
const canSave = computed(() => shown.value.some(k => entries[k]?.views.trim()) && !saving.value)

function blank(): Entry {
  return { views: '', likes: '', comments: '', shares: '', reposts: '', saves: '', avg_watch_s: '', full_watch_pct: '', read_id: null }
}

function show(key: string) {
  if (!entries[key]) entries[key] = blank()
  if (!shown.value.includes(key)) shown.value = [...shown.value, key]
}

function hide(key: string) {
  shown.value = shown.value.filter(k => k !== key)
}

function fill(key: string, r: Partial<ReadResult>, readId: number) {
  show(key)
  const e = entries[key]!
  for (const f of [...FIELDS, ...EXTRA]) {
    const v = r[f.key as keyof ReadResult]
    if (v !== null && v !== undefined && v !== '') e[f.key] = String(v)
  }
  e.read_id = readId
}

function applyReads(list: StatRead[]) {
  reads.value = list
  for (const r of list) {
    if (r.status === 'done' && !applied.has(r.id) && r.result.platform) {
      fill(r.result.platform, r.result, r.id)
      applied.add(r.id)
    }
  }
}

function place(r: StatRead, key: string) {
  fill(key, r.result, r.id)
  applied.add(r.id)
  reads.value = [...reads.value]
}

watch(open, (o) => {
  if (!o) {
    stopPolling()
    return
  }
  shown.value = []
  for (const k of Object.keys(entries)) delete entries[k]
  applied.clear()
  uploadError.value = ''
  postedDay.value = props.results.posted_day
  const start = props.results.posted_on.length ? props.results.posted_on : [props.results.platforms[0]?.key ?? 'tiktok']
  for (const k of start) show(k)
  for (const r of props.results.reads) if (r.status === 'done') applied.delete(r.id)
  applyReads(props.results.reads)
  if (waiting.value.length) startPolling()
})

async function refresh() {
  try {
    const p = await $fetch<PostDetail>(`/api/posts/${encodeURIComponent(props.clipId)}`)
    emit('update', p)
    applyReads(p.results?.reads ?? [])
    if (!waiting.value.length) stopPolling()
  } catch {
    // try again on the next tick
  }
}

function startPolling() {
  if (!timer) timer = setInterval(refresh, 3000)
}
function stopPolling() {
  if (timer) clearInterval(timer)
  timer = null
}
onBeforeUnmount(stopPolling)

async function pick(ev: Event) {
  const files = [...((ev.target as HTMLInputElement).files ?? [])]
  if (fileInput.value) fileInput.value.value = ''
  uploadError.value = ''
  for (const f of files.slice(0, 8)) {
    uploading.value++
    try {
      const image = await toJpeg(f)
      await $fetch(`/api/posts/${encodeURIComponent(props.clipId)}/stats/read`, { method: 'POST', body: { image, source: 'dorian' } })
    } catch (e) {
      uploadError.value = errorText(e)
    } finally {
      uploading.value--
    }
  }
  await refresh()
  if (waiting.value.length) startPolling()
}

async function save() {
  saving.value = true
  const list = shown.value.filter(k => entries[k]?.views.trim()).map(k => ({ platform: k, ...entries[k], posted_day: postedDay.value }))
  const res = await api.post<{ ok: boolean, message: string, post: PostDetail | null }>(
    `/api/posts/${encodeURIComponent(props.clipId)}/stats`, { action: 'save', entries: list })
  saving.value = false
  if (res?.ok && res.post) {
    api.done(res.message)
    emit('update', res.post)
    open.value = false
  }
}
</script>

<template>
  <UDrawer
    v-model:open="open"
    :direction="wide ? 'right' : 'bottom'"
    title="How it did"
    description="Pick screenshots of the post's numbers, or type them. Check them, then save."
    :ui="{ content: wide ? 'w-[30rem] max-w-full' : 'max-h-[92dvh]' }"
  >
    <template #body>
      <div class="space-y-4 pb-[env(safe-area-inset-bottom)]">
        <div class="space-y-2">
          <input ref="fileInput" type="file" accept="image/*" multiple class="hidden" @change="pick">
          <UButton
            label="Read from screenshots"
            icon="i-lucide-image-up"
            color="neutral"
            variant="outline"
            block
            :loading="uploading > 0"
            @click="fileInput?.click()"
          />
          <p class="text-xs text-muted">
            One screenshot per platform: the post or its insights page. The caption model reads them here; nothing leaves the server.
          </p>
          <UAlert v-if="uploadError" color="error" variant="subtle" icon="i-lucide-circle-alert" :title="uploadError" />
          <UAlert
            v-if="waiting.length"
            color="info"
            variant="subtle"
            icon="i-lucide-loader"
            :title="`Reading ${waiting.length} screenshot${waiting.length > 1 ? 's' : ''}`"
            description="About a minute if the model was asleep, a few seconds after that."
          />
          <UAlert v-for="r in failed" :key="r.id" color="warning" variant="subtle" icon="i-lucide-circle-alert" :title="r.error || 'Could not read it'" />
          <div v-for="r in unplaced" :key="r.id" class="space-y-2 rounded-lg border border-default p-3 text-sm">
            <p>{{ r.result.note || 'Which platform is this screenshot from?' }}</p>
            <div class="flex flex-wrap gap-1.5">
              <UButton v-for="p in results.platforms" :key="p.key" :label="p.label" size="xs" color="neutral" variant="outline" @click="place(r, p.key)" />
            </div>
          </div>
        </div>

        <div v-for="k in shown" :key="k" class="space-y-3 rounded-xl border border-default bg-elevated/40 p-3">
          <div class="flex items-center gap-2">
            <span class="flex-1 font-semibold">{{ labels[k] }}</span>
            <UBadge v-if="entries[k]?.read_id" label="From screenshot" color="primary" variant="subtle" size="sm" />
            <UButton icon="i-lucide-x" size="xs" color="neutral" variant="ghost" :aria-label="`Remove ${labels[k]}`" @click="hide(k)" />
          </div>
          <div class="grid grid-cols-2 gap-2">
            <UFormField v-for="f in FIELDS" :key="f.key" :label="f.label" :required="f.key === 'views'">
              <UInput v-model="entries[k]![f.key]" placeholder="12.3K" class="w-full" autocomplete="off" autocapitalize="none" :spellcheck="false" />
            </UFormField>
          </div>
          <div class="grid grid-cols-2 gap-2">
            <UFormField v-for="f in EXTRA" :key="f.key" :label="f.label" hint="optional">
              <UInput v-model="entries[k]![f.key]" :placeholder="f.placeholder" class="w-full" autocomplete="off" autocapitalize="none" :spellcheck="false" />
            </UFormField>
          </div>
        </div>

        <div v-if="hidden.length" class="flex flex-wrap gap-1.5">
          <UButton v-for="p in hidden" :key="p.key" :label="p.label" icon="i-lucide-plus" size="xs" color="neutral" variant="outline" @click="show(p.key)" />
        </div>

        <UFormField label="Posted on" description="Numbers count once they are 2 days past this.">
          <UInput v-model="postedDay" type="date" class="w-full" />
        </UFormField>
      </div>
    </template>
    <template #footer>
      <div class="flex gap-2 pb-[env(safe-area-inset-bottom)]">
        <UButton label="Cancel" color="neutral" variant="ghost" class="flex-1 justify-center" @click="open = false" />
        <UButton label="Save numbers" icon="i-lucide-check" class="flex-1 justify-center" :loading="saving" :disabled="!canSave" @click="save" />
      </div>
    </template>
  </UDrawer>
</template>
