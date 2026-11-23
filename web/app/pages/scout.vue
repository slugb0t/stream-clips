<script setup lang="ts">
import type { Scout, ScoutCard } from '~/utils/types'
import { ago, compact } from '~/utils/text'

// Find streamers: who streams the category on Twitch a lot, gets clipped a lot and is live when
// a recorder is free, scored against everyone seen (your streamers included). Suggestions only:
// Add opens the usual Add drawer with the login filled in.
const api = useApi()
const days = ref('7')
const liveOnly = ref(false)
const { data, error, refresh, status } = await useFetch<Scout>('/api/scout', { query: computed(() => ({ days: days.value })) })

const DAYS = [{ label: '3 days', value: '3' }, { label: '7 days', value: '7' }, { label: '14 days', value: '14' }]
const shown = computed(() => (data.value?.suggestions ?? []).filter(s => !liveOnly.value || s.live))
const liveCount = computed(() => (data.value?.suggestions ?? []).filter(s => s.live).length)

const adding = ref(false)
const addLogin = ref('')
function add(s: ScoutCard) {
  addLogin.value = s.login
  adding.value = true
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
      <div class="flex flex-wrap items-center gap-3">
        <UTabs v-model="days" :items="DAYS" :content="false" size="sm" class="min-w-0" />
        <USwitch v-model="liveOnly" :label="`Live now${liveCount ? ` (${liveCount})` : ''}`" />
      </div>

      <LoadError v-if="error" :message="error.message" @retry="refresh()" />
      <template v-else-if="data">
        <p class="text-sm text-muted">
          English streams of {{ data.label }}: hours streamed, how often viewers clip them, typical viewers, and whether they are
          live when one of your {{ data.slots }} recorders is free. Scores are 0 to 100 against everyone seen, your streamers included.
        </p>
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
            {{ liveOnly ? 'None of the suggestions is live right now.' : 'No suggestions yet.' }}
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
                      <span class="size-1.5 rounded-full bg-error" />Live, {{ compact(s.live.viewers) }} watching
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
                <UButton
                  label="Twitch"
                  icon="i-lucide-external-link"
                  size="sm"
                  color="neutral"
                  variant="outline"
                  :to="`https://www.twitch.tv/${encodeURIComponent(s.login)}`"
                  target="_blank"
                  rel="noopener noreferrer"
                />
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
                  <UBadge v-if="(s.beaten_by ?? 0) >= 5" :label="`${s.beaten_by} suggestions score higher`" color="neutral" variant="subtle" size="sm" />
                </p>
                <p class="text-xs text-muted">
                  {{ s.why.length ? s.why.join(' · ') : `not seen live in ${data.label} in this window` }}
                </p>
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
      @added="refresh()"
    />
  </div>
</template>
