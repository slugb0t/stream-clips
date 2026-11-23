<script setup lang="ts">
import type { Category, CategoryInUse, RemovalPreview, Streamer, Streamers } from '~/utils/types'
import { errorText, hoursMinutes } from '~/utils/text'

// The watch list (add, remove, each streamer's categories) and who gets recorded: favorite / auto
// / never, record instead of someone, stop for this stream, and what your judgments do to each
// streamer's clip budget and recording time.
const api = useApi()
const toast = useToast()
const confirm = useConfirm()
const { data, error, refresh, status } = await useFetch<Streamers>('/api/streamers')
const busy = ref<string | null>(null)
const adding = ref(false)

// While a removal finishes (the monitor deletes their files within a poll or two), look again.
let timer: ReturnType<typeof setInterval> | undefined
watch(() => data.value?.removing.length ?? 0, (n) => {
  clearInterval(timer)
  timer = n ? setInterval(() => refresh(), 10000) : undefined
}, { immediate: true })
onBeforeUnmount(() => clearInterval(timer))

const inUse = computed<Category[]>(() => (data.value?.categories ?? []).map(c => ({ id: c.id, name: c.name })))

async function remove(s: Streamer) {
  busy.value = `${s.login}:remove:`
  let prev: RemovalPreview | null = null
  try {
    prev = await $fetch<RemovalPreview>(`/api/streamers/${encodeURIComponent(s.login)}/removal`)
  } catch (e) {
    toast.add({ title: 'Not done', description: errorText(e), color: 'error', icon: 'i-lucide-circle-alert' })
  }
  busy.value = null
  if (!prev) return
  const parts = [`${prev.clips} clips`, `${prev.posts} open posts`, `${prev.gb} GB of recordings and chat`]
  const ok = await confirm({
    title: `Remove ${s.name}?`,
    description: `Stops recording now and deletes ${parts.join(', ')}. ` +
      (prev.posted ? `${prev.posted} posted clips stay as history. ` : '') +
      'Their numbers stay in the pilot reports. This cannot be undone.',
    confirmLabel: 'Remove and delete',
    color: 'error'
  })
  if (ok) act(s, 'remove')
}

// Edit one streamer's categories
const editing = ref<Streamer | null>(null)
const editPicked = ref<Category[]>([])
const editOpen = computed({ get: () => !!editing.value, set: (v: boolean) => { if (!v) editing.value = null } })
function editCategories(s: Streamer) {
  editPicked.value = s.categories.map(c => ({ id: c.id, name: c.name }))
  editing.value = s
}
async function saveCategories() {
  const s = editing.value
  if (!s) return
  busy.value = `${s.login}:categories:`
  const res = await api.post<{ ok: boolean, message: string }>('/api/streamers', { action: 'categories', login: s.login, categories: editPicked.value })
  busy.value = null
  if (res?.ok) {
    api.done(res.message)
    editing.value = null
    refresh()
  }
}

function menu(s: Streamer) {
  return [[
    { label: 'Edit categories', icon: 'i-lucide-tags', onSelect: () => editCategories(s) },
    { label: 'Remove from watch list', icon: 'i-lucide-trash-2', color: 'error' as const, onSelect: () => remove(s) }
  ]]
}

// A category's short name (in captions) and hashtag
const drafts = reactive<Record<string, { short: string, tag: string }>>({})
watch(() => data.value?.categories, (cats) => {
  for (const c of cats ?? []) drafts[c.id] = { short: c.short, tag: c.tag }
}, { immediate: true })
function changed(c: CategoryInUse) {
  const d = drafts[c.id]
  return !!d && (d.short !== c.short || d.tag !== c.tag)
}
async function saveCategory(c: CategoryInUse) {
  const d = drafts[c.id]
  if (!d) return
  busy.value = `cat:${c.id}`
  const res = await api.post<{ ok: boolean, message: string }>(`/api/categories/${encodeURIComponent(c.id)}`, { short: d.short, tag: d.tag })
  busy.value = null
  if (res?.ok) {
    api.done(res.message)
    refresh()
  }
}

async function act(s: Streamer, action: string, extra: Record<string, string> = {}) {
  if (action === 'skip') {
    const ok = await confirm({ title: `Stop recording ${s.name} until this stream ends?`, confirmLabel: 'Stop for this stream', color: 'error' })
    if (!ok) return
  }
  busy.value = `${s.login}:${action}:${extra.out || extra.mode || ''}`
  const res = await api.post<{ ok: boolean, message: string }>('/api/streamers', { action, login: s.login, ...extra })
  busy.value = null
  if (res?.ok) {
    api.done(res.message)
    refresh()
  }
}

function tone(s: Streamer) {
  return s.tone === 'on' ? 'success' : s.tone === 'wait' ? 'warning' : s.live ? 'info' : 'neutral'
}
</script>

<template>
  <div>
    <PageHeader title="Streamers" :subtitle="data ? `${data.used} of ${data.slots} recording slots in use` : ''">
      <template #right>
        <UButton icon="i-lucide-refresh-cw" color="neutral" variant="ghost" square :loading="status === 'pending'" aria-label="Refresh" @click="refresh()" />
        <UButton icon="i-lucide-telescope" label="Find" color="neutral" variant="outline" to="/scout" />
        <UButton v-if="data" icon="i-lucide-plus" label="Add" @click="adding = true" />
      </template>
    </PageHeader>
    <PageBody>
      <LoadError v-if="error" :message="error.message" @retry="refresh()" />
      <template v-else-if="data">
        <p class="text-sm text-muted">
          {{ data.streamers.length }} streamers watched. Each is recorded when live in one of their categories.
          <b>Favorite</b> streamers get a slot first; <b>Never</b> is never recorded.
          "Record instead" and "Stop for this stream" last until that stream ends. Changes apply within about {{ data.poll_s }} seconds.
        </p>

        <div v-if="data.removing.length" class="space-y-2">
          <div v-for="r in data.removing" :key="r.login" class="flex items-center gap-3 rounded-xl border border-default bg-elevated/40 p-3 text-sm">
            <UIcon name="i-lucide-loader" class="size-4 shrink-0 animate-spin text-muted" />
            <span class="min-w-0 flex-1">
              <b>{{ r.name }}</b> <span class="text-muted">removed at {{ r.time }}: deleting their clips and files once nothing of theirs records or renders</span>
            </span>
          </div>
        </div>

        <div class="grid grid-cols-1 gap-3 lg:grid-cols-2">
          <div v-for="s in data.streamers" :key="s.login" class="space-y-3 rounded-xl border border-default bg-elevated/40 p-4">
            <div class="flex items-start gap-3">
              <UAvatar :alt="s.name" size="lg" />
              <div class="min-w-0 flex-1">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="font-display font-bold">{{ s.name }}</span>
                  <UBadge :label="s.state_label" :color="tone(s)" variant="subtle" size="sm" />
                  <UBadge v-if="s.mode === 'favorite'" label="favorite" icon="i-lucide-star" color="warning" variant="subtle" size="sm" />
                  <UBadge v-if="s.picked" label="you picked this stream" color="primary" variant="subtle" size="sm" />
                </div>
                <p v-if="s.live" class="mt-0.5 truncate text-xs text-muted">
                  {{ s.viewers.toLocaleString() }} viewers · {{ s.title }}
                </p>
              </div>
              <UDropdownMenu :items="menu(s)" :content="{ align: 'end' }">
                <UButton
                  icon="i-lucide-ellipsis-vertical"
                  color="neutral"
                  variant="ghost"
                  square
                  size="sm"
                  :loading="busy === `${s.login}:remove:`"
                  :aria-label="`More for ${s.name}`"
                />
              </UDropdownMenu>
            </div>

            <div class="flex flex-wrap items-center gap-1.5">
              <UIcon name="i-lucide-gamepad-2" class="size-3.5 text-muted" />
              <UBadge v-for="c in s.categories" :key="c.id" :label="c.name" color="neutral" variant="outline" size="sm" class="max-w-full truncate" />
              <UButton label="Edit" size="xs" color="neutral" variant="link" class="px-1" @click="editCategories(s)" />
            </div>

            <UFieldGroup size="sm" class="w-full">
              <UButton
                v-for="m in data.modes"
                :key="m.key"
                :label="m.label"
                :color="s.mode === m.key ? 'primary' : 'neutral'"
                :variant="s.mode === m.key ? 'solid' : 'outline'"
                class="flex-1 justify-center"
                :loading="busy === `${s.login}:mode:${m.key}`"
                @click="s.mode !== m.key && act(s, 'mode', { mode: m.key })"
              />
            </UFieldGroup>

            <dl class="grid grid-cols-2 gap-2 text-xs">
              <div class="rounded-lg bg-muted/60 p-2">
                <dt class="text-muted">
                  Recorded this run
                </dt>
                <dd class="font-semibold">
                  {{ hoursMinutes(s.covered_s) }}
                </dd>
              </div>
              <div class="rounded-lg bg-muted/60 p-2">
                <dt class="text-muted">
                  Clips in 24 h
                </dt>
                <dd class="font-semibold">
                  {{ s.clips_24h }}
                  <NuxtLink :to="{ path: '/posts', query: { channel: s.login } }" class="ml-1 font-normal text-primary">drafts</NuxtLink>
                </dd>
              </div>
            </dl>
            <p class="text-xs text-muted">
              <UIcon name="i-lucide-thumbs-up" class="mr-1 inline size-3.5 align-[-2px]" />{{ s.taste.text }}
            </p>
            <p class="text-xs text-muted">
              <UIcon name="i-lucide-webcam" class="mr-1 inline size-3.5 align-[-2px]" />{{ s.cam }}
              <ULink v-if="s.frame" :to="s.frame" target="_blank" class="text-primary">see frame</ULink>
              <span v-if="s.asked"> · new measurement asked ({{ s.asked }})</span>
            </p>

            <div v-if="s.actions.swap.length || s.actions.skip || s.actions.clear || s.actions.measure" class="flex flex-wrap gap-1.5">
              <UButton
                v-for="o in s.actions.swap"
                :key="o"
                :label="`Record instead of ${o}`"
                icon="i-lucide-repeat"
                size="sm"
                color="primary"
                variant="soft"
                :loading="busy === `${s.login}:swap:${o}`"
                @click="act(s, 'swap', { out: o })"
              />
              <UButton v-if="s.actions.skip" label="Stop for this stream" icon="i-lucide-square" size="sm" color="error" variant="soft" :loading="busy === `${s.login}:skip:`" @click="act(s, 'skip')" />
              <UButton v-if="s.actions.clear" label="Back to normal" icon="i-lucide-rotate-ccw" size="sm" color="neutral" variant="soft" :loading="busy === `${s.login}:clear:`" @click="act(s, 'clear')" />
              <UButton v-if="s.actions.measure" label="Measure webcam now" icon="i-lucide-scan-face" size="sm" color="neutral" variant="soft" :loading="busy === `${s.login}:measure:`" @click="act(s, 'measure')" />
            </div>
          </div>
        </div>

        <section v-if="data.categories.length">
          <SectionTitle title="Categories" icon="i-lucide-gamepad-2" />
          <div class="divide-y divide-default rounded-xl border border-default bg-elevated/40">
            <div v-for="c in data.categories" :key="c.id" class="space-y-2 p-4">
              <div class="flex flex-wrap items-center gap-2">
                <span class="font-semibold">{{ c.name }}</span>
                <UBadge v-if="c.default" label="default" color="primary" variant="subtle" size="sm" />
                <span class="text-xs text-muted">{{ c.streamers.length ? c.streamers.join(', ') : 'nobody yet' }}</span>
              </div>
              <div v-if="drafts[c.id]" class="grid grid-cols-1 gap-2 sm:grid-cols-[1fr_1fr_auto]">
                <UFormField label="Name in captions" size="sm">
                  <UInput v-model="drafts[c.id]!.short" class="w-full" maxlength="40" />
                </UFormField>
                <UFormField label="Hashtag" size="sm">
                  <UInput v-model="drafts[c.id]!.tag" class="w-full" maxlength="41" autocapitalize="none" />
                </UFormField>
                <UButton
                  label="Save"
                  size="sm"
                  class="justify-center self-end"
                  :disabled="!changed(c)"
                  :loading="busy === `cat:${c.id}`"
                  @click="saveCategory(c)"
                />
              </div>
            </div>
          </div>
          <p class="mt-2 text-xs text-muted">
            Captions say "playing" plus the name in captions, and every post of the category starts with its hashtag.
          </p>
        </section>

        <section>
          <SectionTitle title="What your feedback says" icon="i-lucide-brain" />
          <div class="space-y-3 rounded-xl border border-default bg-elevated/40 p-4 text-sm">
            <p class="text-muted">
              {{ data.learned.n_good }} clips judged good and {{ data.learned.n_bad }} bad. Approve, Done or Reject on Posts, Good or Bad clip on
              Pilot review; the latest one counts per clip.
            </p>
            <div>
              <p class="mb-1.5 text-xs font-semibold uppercase tracking-wide text-success">
                Liked for
              </p>
              <div class="flex flex-wrap gap-1.5">
                <UBadge v-for="t in data.learned.good" :key="t.key" :label="`${t.label} (${t.n})`" color="success" variant="subtle" />
                <span v-if="!data.learned.good.length" class="text-muted">no tags yet</span>
              </div>
            </div>
            <div>
              <p class="mb-1.5 text-xs font-semibold uppercase tracking-wide text-error">
                Disliked for
              </p>
              <div class="flex flex-wrap gap-1.5">
                <UBadge v-for="t in data.learned.bad" :key="t.key" :label="`${t.label} (${t.n})`" color="error" variant="subtle" />
                <span v-if="!data.learned.bad.length" class="text-muted">no tags yet</span>
              </div>
            </div>
            <p class="text-xs text-muted">
              Used for each streamer's clips per hour and recording time, the order of drafts on Posts, and the caption model's rating of new
              clips. Timing tags are counted for a later change to where clips start and end; they do not move the cuts yet.
            </p>
          </div>
        </section>
      </template>
      <div v-else class="grid grid-cols-1 gap-3 lg:grid-cols-2">
        <USkeleton v-for="i in 4" :key="i" class="h-56 rounded-xl" />
      </div>
    </PageBody>

    <AddStreamer
      v-if="data"
      v-model:open="adding"
      :default-category="data.default_category"
      :in-use="inUse"
      :full="data.streamers.length >= data.max_streamers"
      @added="refresh()"
    />

    <UDrawer v-model:open="editOpen" :title="editing ? `${editing.name}: categories` : ''" description="They are recorded when live in one of these.">
      <template #body>
        <div class="pb-[env(safe-area-inset-bottom)]">
          <CategoryPicker v-model="editPicked" :suggestions="[data?.default_category, ...inUse]" />
        </div>
      </template>
      <template #footer>
        <div class="flex gap-2 pb-[env(safe-area-inset-bottom)]">
          <UButton label="Cancel" color="neutral" variant="ghost" class="flex-1 justify-center" @click="editing = null" />
          <UButton
            label="Save"
            class="flex-1 justify-center"
            :disabled="!editPicked.length"
            :loading="!!editing && busy === `${editing.login}:categories:`"
            @click="saveCategories"
          />
        </div>
      </template>
    </UDrawer>
  </div>
</template>
