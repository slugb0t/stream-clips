<script setup lang="ts">
import { useMediaQuery } from '@vueuse/core'
import type { Category, Scout, ScoutCard } from '~/utils/types'
import { ago, compact } from '~/utils/text'

// Find streamers: who streams a category on Twitch a lot, gets clipped a lot and is live when a
// recorder is free, scored against everyone seen (your streamers included). One tab per scouted
// category, each sampled on its own. Suggestions only: Add opens the usual Add drawer with the
// login filled in and the tab's category picked.
const api = useApi()
const route = useRoute()
const router = useRouter()
const days = ref('7')
const category = ref(typeof route.query.category === 'string' ? route.query.category : '')
const liveOnly = ref(false)
const { data, error, refresh, status } = await useFetch<Scout>('/api/scout', {
  query: computed(() => ({ days: days.value, ...(category.value ? { category: category.value } : {}) }))
})

// the tab shown: the server picks the first one when none (or a removed one) is asked for
const active = computed({
  get: () => data.value?.category ?? category.value,
  set: (c: string) => {
    category.value = c
  }
})
watch(category, (c) => {
  if (c !== route.query.category) router.replace({ query: { ...route.query, category: c || undefined } })
})

const DAYS = [{ label: '3 days', value: '3' }, { label: '7 days', value: '7' }, { label: '14 days', value: '14' }]
const tabs = computed(() => (data.value?.scouted ?? []).map(c => ({ label: c.label, value: c.id })))
const current = computed(() => data.value?.scouted.find(c => c.id === data.value?.category) ?? null)
const shown = computed(() => (data.value?.suggestions ?? []).filter(s => !liveOnly.value || s.live))
const liveCount = computed(() => (data.value?.suggestions ?? []).filter(s => s.live).length)

const adding = ref(false)
const addLogin = ref('')
function add(s: ScoutCard) {
  addLogin.value = s.login
  adding.value = true
}

// the categories to scout: the tabs (a side pane on desktop, a bottom drawer on phones)
const wide = useMediaQuery('(min-width: 1024px)')
const catsOpen = ref(false)
const draft = ref<Category[]>([])
const savingCats = ref(false)
function editCategories() {
  draft.value = (data.value?.scouted ?? []).map(c => ({ id: c.id, name: c.name }))
  catsOpen.value = true
}
const catSuggestions = computed(() => [data.value?.default_category, ...(data.value?.categories ?? []), ...(data.value?.streamer_games ?? [])])
const tooMany = computed(() => draft.value.length > (data.value?.max_scouted ?? 6))
async function saveCategories() {
  savingCats.value = true
  const res = await api.post<{ ok: boolean, message: string }>('/api/scout', { action: 'categories', categories: draft.value })
  savingCats.value = false
  if (res?.ok) {
    api.done(res.message)
    catsOpen.value = false
    const ids = draft.value.map(c => c.id)
    const fresh = ids.find(id => !data.value?.scouted.some(c => c.id === id))
    const next = fresh ?? (ids.includes(active.value) ? active.value : ids[0] ?? '')
    if (next !== active.value) category.value = next // jump to the one just added (the query change reloads)
    else refresh()
  }
}

const busy = ref<string | null>(null)
async function setHidden(login: string, action: 'hide' | 'unhide') {
  busy.value = `${login}:${action}`
  const res = await api.post<{ ok: boolean, message: string }>('/api/scout', { action, login })
  busy.value = null
  if (res?.ok) {
    api.done(res.message)
    refresh()
  }
}

const typeLabel: Record<string, string> = { partner: 'Partner', affiliate: 'Affiliate' }
function scoreColor(n: number) {
  return n >= 70 ? 'text-primary' : n >= 45 ? 'text-default' : 'text-muted'
}
</script>

<template>
  <div>
    <PageHeader title="Find streamers" :subtitle="data ? `${data.label} on Twitch, past ${data.days} days` : ''">
      <template #right>
        <UButton icon="i-lucide-refresh-cw" color="neutral" variant="ghost" square :loading="status === 'pending'" aria-label="Refresh" @click="refresh()" />
      </template>
    </PageHeader>
    <PageBody>
      <div v-if="data" class="flex items-center gap-2">
        <div class="min-w-0 flex-1 overflow-x-auto">
          <UTabs v-if="tabs.length > 1" v-model="active" :items="tabs" :content="false" class="w-max min-w-full" />
          <p v-else class="text-sm font-semibold">
            {{ current?.name }}
          </p>
        </div>
        <UButton label="Categories" icon="i-lucide-list-plus" size="sm" color="neutral" variant="outline" class="shrink-0" @click="editCategories" />
      </div>
      <div class="flex flex-wrap items-center gap-3">
        <UTabs v-model="days" :items="DAYS" :content="false" size="sm" class="min-w-0" />
        <USwitch v-model="liveOnly" :label="`Live now${liveCount ? ` (${liveCount})` : ''}`" />
      </div>

      <LoadError v-if="error" :message="error.message" @retry="refresh()" />
      <template v-else-if="data">
        <details class="rounded-xl border border-default bg-elevated/40 p-4">
          <summary class="cursor-pointer text-sm font-semibold">How discovery scores work <span class="font-normal text-muted">0 to 100</span></summary>
          <p class="mt-3 text-xs text-muted">Compared with {{ data.score_cohort }} scored streamers in {{ data.label }} over {{ data.days }} days, including your streamers. Higher means a stronger discovery signal.</p>
          <div class="mt-3 flex h-3 overflow-hidden rounded-full" aria-hidden="true"><span v-for="factor in data.score_model" :key="factor.key" :class="{ 'bg-primary': factor.key === 'moments', 'bg-info': factor.key === 'hours', 'bg-success': factor.key === 'free', 'bg-warning': factor.key === 'viewers' }" :style="{ width: `${100 * factor.weight}%` }" /></div>
          <div class="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-4">
            <div v-for="factor in data.score_model" :key="factor.key" class="text-xs"><span class="mr-1 inline-block size-2 rounded-full" :class="{ 'bg-primary': factor.key === 'moments', 'bg-info': factor.key === 'hours', 'bg-success': factor.key === 'free', 'bg-warning': factor.key === 'viewers' }" /><b>{{ Math.round(100 * factor.weight) }}%</b><p class="mt-1 text-muted">{{ factor.label }}</p></div>
          </div>
          <p class="mt-3 text-xs text-muted">{{ data.early ? 'Early sampling uses clip moments and viewers until a full day has been sampled.' : 'Hours, clip moments per hour, and viewers use relative ranks. Recorder availability uses the share of live time with a free recording slot.' }} Open a streamer's breakdown to see their actual points.</p>
        </details>
        <UAlert
          v-if="data.error"
          color="warning"
          variant="subtle"
          icon="i-lucide-circle-alert"
          :title="`Twitch could not be read ${ago(data.error.t)}`"
          :description="data.error.error"
        />
        <UAlert
          v-if="data.early"
          color="info"
          variant="subtle"
          icon="i-lucide-telescope"
          title="Early look"
          :description="data.sampling_since
            ? `Watching Twitch since ${ago(data.sampling_since)}. Until a full day is sampled the score uses clip moments and viewers only; hours and free recorder time fill in over the next days.`
            : 'Nothing sampled yet: the first look at Twitch runs within 10 minutes.'"
        />

        <section>
          <SectionTitle title="Suggestions" icon="i-lucide-sparkles">
            <span class="text-xs text-muted">{{ data.considered }} streamers seen</span>
          </SectionTitle>
          <div v-if="!shown.length" class="rounded-xl border border-dashed border-default p-6 text-center text-sm text-muted">
            {{ liveOnly ? 'None of the suggestions is live right now.' : data.sweeping ? `The first look at ${data.label} on Twitch runs within 10 minutes.` : 'No suggestions yet.' }}
          </div>
          <div class="grid grid-cols-1 gap-3 lg:grid-cols-2">
            <div v-for="s in shown" :key="s.login" class="space-y-2 rounded-xl border border-default bg-elevated/40 p-3">
              <div class="flex items-center gap-3">
                <img v-if="s.image" :src="s.image" alt="" class="size-10 shrink-0 rounded-full object-cover" referrerpolicy="no-referrer">
                <div v-else class="flex size-10 shrink-0 items-center justify-center rounded-full bg-accented/50">
                  <UIcon name="i-lucide-user" class="size-5 text-muted" />
                </div>
                <div class="min-w-0 flex-1">
                  <p class="flex items-center gap-1.5">
                    <span class="truncate font-semibold">{{ s.name }}</span>
                    <UBadge v-if="typeLabel[s.type]" :label="typeLabel[s.type]" color="neutral" variant="subtle" size="sm" class="shrink-0" />
                  </p>
                  <p class="flex flex-wrap items-center gap-1.5 text-xs text-muted">
                    <span v-if="s.live" class="inline-flex items-center gap-1 font-medium text-error">
                      <span class="size-1.5 rounded-full bg-error" />Live{{ s.live.other ? ` in ${s.live.other}` : '' }}, {{ compact(s.live.viewers) }} watching
                    </span>
                    <span v-else-if="s.last_seen">seen {{ ago(s.last_seen) }}</span>
                    <UBadge v-if="s.removed_before" label="Watched before" color="neutral" variant="outline" size="sm" />
                  </p>
                </div>
                <div class="shrink-0 text-right">
                  <div class="font-display text-2xl font-extrabold tabular-nums leading-none" :class="scoreColor(s.score)">
                    {{ s.score }}
                  </div>
                  <div class="text-[11px] text-muted">
                    score
                  </div>
                </div>
              </div>
              <ul class="space-y-0.5 text-sm text-toned">
                <li v-for="w in s.why" :key="w" class="flex gap-1.5">
                  <span class="text-muted">·</span><span class="min-w-0">{{ w }}</span>
                </li>
              </ul>
              <ScoutScoreBreakdown :value="s" />
              <p v-if="s.live?.title" class="truncate text-xs text-muted">
                "{{ s.live.title }}"
              </p>
              <a
                v-if="s.top_clip"
                :href="`https://clips.twitch.tv/${encodeURIComponent(s.top_clip.id)}`"
                target="_blank"
                rel="noopener noreferrer"
                class="flex items-center gap-1.5 text-xs text-primary hover:underline"
              >
                <UIcon name="i-lucide-clapperboard" class="size-3.5 shrink-0" />
                <span class="truncate">Best clip, {{ compact(s.top_clip.views) }} views: {{ s.top_clip.title }}</span>
              </a>
              <div class="flex flex-wrap gap-2 pt-1">
                <UButton label="Add" icon="i-lucide-user-plus" size="sm" :disabled="data.full" @click="add(s)" />
                <a :href="`https://www.twitch.tv/${encodeURIComponent(s.login)}`" target="_blank" rel="noopener noreferrer" class="inline-flex items-center gap-1.5 rounded-md border border-default px-2.5 py-1.5 text-sm font-medium hover:bg-elevated"><UIcon name="i-lucide-external-link" class="size-4" />Twitch</a>
                <UButton
                  label="Not for me"
                  icon="i-lucide-eye-off"
                  size="sm"
                  color="neutral"
                  variant="ghost"
                  :loading="busy === `${s.login}:hide`"
                  @click="setHidden(s.login, 'hide')"
                />
              </div>
            </div>
          </div>
        </section>

        <section>
          <SectionTitle title="Your streamers" icon="i-lucide-radio-tower">
            <span class="text-xs text-muted">same score</span>
          </SectionTitle>
          <div class="divide-y divide-default overflow-hidden rounded-xl border border-default">
            <div v-for="s in data.watched" :key="s.login" class="flex items-start gap-3 px-3 py-2">
              <img v-if="s.image" :src="s.image" alt="" class="mt-0.5 size-8 shrink-0 rounded-full object-cover" referrerpolicy="no-referrer">
              <div v-else class="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-full bg-accented/50">
                <UIcon name="i-lucide-user" class="size-4 text-muted" />
              </div>
              <div class="min-w-0 flex-1">
                <p class="flex flex-wrap items-center gap-1.5">
                  <span class="font-medium">{{ s.name }}</span>
                  <span v-if="s.live" class="size-1.5 rounded-full bg-error" aria-label="live" />
                  <UBadge v-if="s.quiet" label="Quiet this week" color="warning" variant="subtle" size="sm" />
                  <NuxtLink v-if="s.recorded_here === false" to="/streamers">
                    <UBadge :label="`Not recorded in ${data.label}`" color="neutral" variant="outline" size="sm" />
                  </NuxtLink>
                  <UBadge v-if="(s.beaten_by ?? 0) >= 5" :label="`${s.beaten_by} suggestions score higher`" color="neutral" variant="subtle" size="sm" />
                </p>
                <p class="text-xs text-muted">
                  {{ s.why.length ? s.why.join(' · ') : `not seen live in ${data.label} in this window` }}
                </p>
                <ScoutScoreBreakdown :value="s" class="mt-2" />
              </div>
              <div class="shrink-0 font-display text-lg font-bold tabular-nums" :class="scoreColor(s.score)">
                {{ s.score }}
              </div>
            </div>
          </div>
        </section>

        <FoldSection v-if="data.hidden.length" title="Hidden from suggestions" icon="i-lucide-eye-off" :count="data.hidden.length">
          <ul class="divide-y divide-default">
            <li v-for="h in data.hidden" :key="h.login" class="flex items-center gap-2 py-1.5">
              <span class="min-w-0 flex-1 truncate">{{ h.name }}</span>
              <span class="shrink-0 text-xs text-muted">{{ ago(h.at) }}</span>
              <UButton
                label="Show again"
                icon="i-lucide-undo-2"
                size="xs"
                color="neutral"
                variant="outline"
                :loading="busy === `${h.login}:unhide`"
                @click="setHidden(h.login, 'unhide')"
              />
            </li>
          </ul>
        </FoldSection>
      </template>
    </PageBody>

    <AddStreamer
      v-if="data"
      v-model:open="adding"
      :default-category="data.default_category"
      :in-use="data.categories"
      :full="data.full"
      :initial-login="addLogin"
      :initial-categories="current ? [{ id: current.id, name: current.name }] : undefined"
      @added="refresh()"
    />

    <UDrawer
      v-model:open="catsOpen"
      :direction="wide ? 'right' : 'bottom'"
      title="Categories to scout"
      :description="`Each one is sampled on its own and gets its own tab. Up to ${data?.max_scouted ?? 6}.`"
      :ui="{ content: wide ? 'w-[30rem] max-w-full' : 'max-h-[92dvh]' }"
    >
      <template #body>
        <div class="space-y-3 pb-[env(safe-area-inset-bottom)]">
          <CategoryPicker v-model="draft" :suggestions="catSuggestions" top />
          <p v-if="tooMany" class="text-xs text-error">
            At most {{ data?.max_scouted ?? 6 }} categories.
          </p>
          <p class="text-xs text-muted">
            A new category shows Twitch's top clips of the past week within 10 minutes, and hours fill in from then on.
            Removing one stops sampling it. Scouting records nothing: who gets recorded, and in which categories, stays on the Streamers page.
          </p>
        </div>
      </template>
      <template #footer>
        <div class="flex gap-2 pb-[env(safe-area-inset-bottom)]">
          <UButton label="Cancel" color="neutral" variant="ghost" class="flex-1 justify-center" @click="catsOpen = false" />
          <UButton
            label="Save"
            class="flex-1 justify-center"
            :disabled="!draft.length || tooMany"
            :loading="savingCats"
            @click="saveCategories"
          />
        </div>
      </template>
    </UDrawer>
  </div>
</template>
