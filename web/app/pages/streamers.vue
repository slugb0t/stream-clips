<script setup lang="ts">
import { useMediaQuery } from '@vueuse/core'
import type { Category, CategoryInUse, RemovalPreview, Streamer, Streamers } from '~/utils/types'
import { ago, compact, errorText, hoursMinutes } from '~/utils/text'

// The watch list (add, remove, each streamer's categories, who is in each category) and who gets
// recorded: Auto / Priority / Off, record instead of someone, stop for this stream, and what your
// judgments do to each streamer's clip budget and recording time.
const api = useApi()
const toast = useToast()
const confirm = useConfirm()
const { data, error, refresh, status } = await useFetch<Streamers>('/api/streamers')
const busy = ref<string | null>(null)
const adding = ref(false)

// Settings' "Get started" sends people here with ?add=1 to open the add sheet straight away.
const route = useRoute()
const router = useRouter()
onMounted(() => {
  if (route.query.add === undefined || !data.value?.setup.login) return
  adding.value = true
  router.replace({ query: { ...route.query, add: undefined } })
})

// While a removal finishes (the monitor deletes their files within a poll or two), look again.
let timer: ReturnType<typeof setInterval> | undefined
watch(() => data.value?.removing.length ?? 0, (n) => {
  clearInterval(timer)
  timer = n ? setInterval(() => refresh(), 10000) : undefined
}, { immediate: true })
onBeforeUnmount(() => clearInterval(timer))

const inUse = computed<Category[]>(() => (data.value?.categories ?? []).map(c => ({ id: c.id, name: c.name })))
const wide = useMediaQuery('(min-width: 1024px)')
const byLogin = computed(() => new Map((data.value?.streamers ?? []).map(s => [s.login, s])))
function modeHint(mode: string) {
  return data.value?.modes.find(m => m.key === mode)?.hint ?? ''
}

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

// Who is recorded in a category: add a watched streamer, or take one out (their last category stays)
function addable(c: CategoryInUse) {
  return (data.value?.streamers ?? []).filter(s => !c.streamers.includes(s.login))
}
function addItems(c: CategoryInUse) {
  return [addable(c).map(s => ({ label: s.name, icon: 'i-lucide-user-plus', onSelect: () => member(c, s.login, 'add') }))]
}
function onlyCategory(login: string) {
  return (byLogin.value.get(login)?.categories.length ?? 0) <= 1
}
async function member(c: CategoryInUse, login: string, action: 'add' | 'remove') {
  const s = byLogin.value.get(login)
  if (action === 'remove' && s?.tone === 'on') {
    const ok = await confirm({
      title: `Stop recording ${s.name} in ${c.name}?`,
      description: `They are recording right now. If that stream is in ${c.name}, the recording stops within a minute.`,
      confirmLabel: 'Take them out',
      color: 'error'
    })
    if (!ok) return
  }
  busy.value = `member:${c.id}:${login}`
  const res = await api.post<{ ok: boolean, message: string }>(`/api/categories/${encodeURIComponent(c.id)}`, { action, login })
  busy.value = null
  if (res?.ok) {
    api.done(res.message)
    refresh()
  }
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
        <UButton v-if="data?.setup.login" icon="i-lucide-telescope" label="Find" color="neutral" variant="outline" to="/scout" />
        <UButton v-if="data?.setup.login" icon="i-lucide-plus" label="Add" @click="adding = true" />
      </template>
    </PageHeader>
    <PageBody>
      <LoadError v-if="error" :message="error.message" @retry="refresh()" />
      <template v-else-if="data">
        <div v-if="!data.streamers.length && !data.removing.length" class="rounded-xl border border-dashed border-default p-6 text-center">
          <UIcon :name="data.setup.login ? 'i-lucide-radio-tower' : 'i-lucide-key-round'" class="mx-auto size-8 text-muted" />
          <template v-if="data.setup.login">
            <p class="mt-2 font-display font-bold">
              No streamers yet
            </p>
            <p class="mx-auto mt-1 max-w-md text-sm text-muted">
              Add the Twitch streamers you want clipped. Each one is recorded when live in one of the categories you pick
              for them. Or let Find streamers suggest some.
            </p>
            <div class="mt-4 flex flex-wrap justify-center gap-2">
              <UButton icon="i-lucide-plus" label="Add a streamer" @click="adding = true" />
              <UButton icon="i-lucide-telescope" label="Find streamers" color="neutral" variant="outline" to="/scout" />
            </div>
          </template>
          <template v-else>
            <p class="mt-2 font-display font-bold">
              Log in to Twitch first
            </p>
            <p class="mx-auto mt-1 max-w-md text-sm text-muted">
              Adding a streamer checks their account on Twitch, which needs your own Twitch app and its login.
              Settings shows the steps.
            </p>
            <UButton to="/settings#connections" icon="i-lucide-list-checks" label="Open setup in Settings" class="mt-4" />
          </template>
        </div>

        <p v-else class="text-sm text-muted">
          {{ data.streamers.length }} streamers watched, {{ data.slots }} recording slots. A streamer is recorded when live in one of
          their categories and a slot is free; <b>Auto</b>, <b>Priority</b> or <b>Off</b> on each card decides who gets one first.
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
              <div class="relative shrink-0">
                <UAvatar
                  :src="s.profile?.avatar || undefined"
                  :alt="s.name"
                  size="xl"
                  :class="s.live ? 'ring-2 ring-success ring-offset-2 ring-offset-(--ui-bg)' : 'opacity-70 grayscale'"
                />
                <span v-if="s.live" class="absolute -bottom-1.5 left-1/2 -translate-x-1/2 rounded bg-error px-1 text-[10px] font-bold uppercase leading-4 text-white">live</span>
              </div>
              <div class="min-w-0 flex-1">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="font-display font-bold">{{ s.name }}</span>
                  <UTooltip v-if="s.profile?.partner === 'partner'" text="Twitch partner">
                    <UIcon name="i-lucide-badge-check" class="size-4 text-primary" />
                  </UTooltip>
                  <UBadge :label="s.state_label" :color="tone(s)" variant="subtle" size="sm" />
                  <UBadge v-if="s.mode === 'favorite'" label="priority" icon="i-lucide-star" color="warning" variant="subtle" size="sm" />
                  <UBadge v-if="s.picked" label="you picked this stream" color="primary" variant="subtle" size="sm" />
                </div>
                <p v-if="s.live" class="mt-0.5 truncate text-xs text-muted">
                  {{ s.viewers.toLocaleString() }} viewers<template v-if="s.profile?.live_since">
                    · live {{ hoursMinutes(Date.now() / 1000 - s.profile.live_since) }}
                  </template> · {{ s.title }}
                </p>
                <p v-else class="mt-0.5 text-xs text-muted">
                  {{ s.profile?.last_live ? `Last online ${ago(s.profile.last_live)}` : 'Not seen live yet' }}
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

            <div class="space-y-1.5">
              <UFieldGroup size="sm" class="w-full">
                <UButton
                  v-for="m in data.modes"
                  :key="m.key"
                  :label="m.label"
                  :title="m.hint"
                  :color="s.mode === m.key ? 'primary' : 'neutral'"
                  :variant="s.mode === m.key ? 'solid' : 'outline'"
                  class="flex-1 justify-center"
                  :loading="busy === `${s.login}:mode:${m.key}`"
                  @click="s.mode !== m.key && act(s, 'mode', { mode: m.key })"
                />
              </UFieldGroup>
              <p class="text-xs text-muted">
                {{ modeHint(s.mode) }}
              </p>
            </div>

            <dl class="grid grid-cols-2 gap-2 text-xs sm:grid-cols-3">
              <div class="rounded-lg bg-muted/60 p-2">
                <dt class="text-muted">
                  Followers
                </dt>
                <dd class="font-semibold" :title="s.profile?.followers ? s.profile.followers.toLocaleString() : 'Counted every 6 hours'">
                  {{ compact(s.profile?.followers) }}
                </dd>
              </div>
              <div class="rounded-lg bg-muted/60 p-2">
                <dt class="text-muted">
                  Usual viewers
                </dt>
                <dd class="font-semibold" :title="s.profile?.peak_viewers_7d ? `Peak ${s.profile.peak_viewers_7d.toLocaleString()} this week` : 'From the last 7 days'">
                  {{ s.profile?.avg_viewers_7d ? compact(s.profile.avg_viewers_7d) : '-' }}
                </dd>
              </div>
              <div class="rounded-lg bg-muted/60 p-2">
                <dt class="text-muted">
                  Live this week
                </dt>
                <dd class="font-semibold">
                  {{ s.profile?.hours_7d ? `${s.profile.hours_7d} h` : '-' }}<span v-if="s.profile?.streams_7d" class="font-normal text-muted">
                    in {{ s.profile.streams_7d }} {{ s.profile.streams_7d === 1 ? 'stream' : 'streams' }}</span>
                </dd>
              </div>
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
                <span class="text-xs text-muted">{{ c.streamers.length }} recorded in it</span>
              </div>
              <div class="flex flex-wrap items-center gap-1.5">
                <UBadge v-for="l in c.streamers" :key="l" color="neutral" variant="outline" size="md" class="max-w-full gap-1">
                  <span class="truncate">{{ byLogin.get(l)?.name ?? l }}</span>
                  <UIcon v-if="busy === `member:${c.id}:${l}`" name="i-lucide-loader" class="size-3.5 animate-spin" />
                  <button
                    v-else-if="!onlyCategory(l)"
                    type="button"
                    class="-mr-1 rounded p-0.5 hover:bg-accented"
                    :aria-label="`Stop recording ${byLogin.get(l)?.name ?? l} in ${c.name}`"
                    :title="`Stop recording them in ${c.name}`"
                    @click="member(c, l, 'remove')"
                  >
                    <UIcon name="i-lucide-x" class="size-3.5" />
                  </button>
                </UBadge>
                <span v-if="!c.streamers.length" class="text-xs text-muted">nobody yet</span>
                <UDropdownMenu v-if="addable(c).length" :items="addItems(c)" :content="{ align: 'start' }" :ui="{ content: 'max-h-72' }">
                  <UButton
                    label="Add streamer"
                    icon="i-lucide-plus"
                    size="xs"
                    color="neutral"
                    variant="ghost"
                    :loading="!!busy?.startsWith(`member:${c.id}:`) && !c.streamers.some(l => busy === `member:${c.id}:${l}`)"
                  />
                </UDropdownMenu>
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
            A streamer is recorded when live in any of their categories, and keeps at least one (no x on their last).
            Captions say "playing" plus the name in captions, and every post of the category starts with its hashtag.
          </p>
        </section>

        <section v-if="data.learned.n_good || data.learned.n_bad">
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

    <UDrawer
      v-model:open="editOpen"
      :direction="wide ? 'right' : 'bottom'"
      :title="editing ? `${editing.name}: categories` : ''"
      description="They are recorded when live in one of these."
      :ui="{ content: wide ? 'w-[30rem] max-w-full' : 'max-h-[92dvh]' }"
    >
      <template #body>
        <div class="pb-[env(safe-area-inset-bottom)]">
          <CategoryPicker v-model="editPicked" :suggestions="[data?.default_category, ...inUse]" top />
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
