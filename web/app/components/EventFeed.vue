<script setup lang="ts">
import type { EventItem, EventsData, SpikeItem, Tone } from '~/utils/types'
import { useMediaQuery, refDebounced } from '@vueuse/core'
import { dayLabel } from '~/utils/text'

// What happened lately, in plain words: one row per event, chat spikes and disk clean-ups one row
// per hour. Filter by kind, show the routine rows (services starting, regular checks), and open a
// row for its clips or the raw details. "What these mean" explains the words and colors.
const props = defineProps<{ avatars?: Record<string, string> }>()

const wide = useMediaQuery('(min-width: 1024px)')
const group = ref('')
const routine = ref(false)
const tone = ref('')
const login = ref('')
const period = ref('all')
const search = ref('')
const debouncedSearch = refDebounced(search, 300)
const periodItems = [{ label: 'All recent history', value: 'all' }, { label: 'Last 24 hours', value: '24h' }, { label: 'Last 7 days', value: '7d' }, { label: 'Last 30 days', value: '30d' }]
const toneItems = [{ label: 'Any severity', value: '' }, { label: 'Success', value: 'success' }, { label: 'Information', value: 'info' }, { label: 'Warning', value: 'warning' }, { label: 'Error', value: 'error' }, { label: 'Routine / neutral', value: 'neutral' }]
const groupItems = computed(() => [{ label: 'Any event type', value: '' }, ...(data.value?.groups ?? []).map(g => ({ label: g.label, value: g.key }))])
const streamerItems = computed(() => [{ label: 'Any streamer', value: '' }, ...(data.value?.streamers ?? [])])
const filters = computed(() => [
  ...(group.value ? [{ key: 'group', label: groupItems.value.find(g => g.value === group.value)?.label ?? group.value, clear: () => { group.value = '' } }] : []),
  ...(tone.value ? [{ key: 'tone', label: toneItems.find(t => t.value === tone.value)?.label ?? tone.value, clear: () => { tone.value = '' } }] : []),
  ...(login.value ? [{ key: 'login', label: streamerItems.value.find(t => t.value === login.value)?.label ?? login.value, clear: () => { login.value = '' } }] : []),
  ...(period.value !== 'all' ? [{ key: 'period', label: periodItems.find(t => t.value === period.value)!.label, clear: () => { period.value = 'all' } }] : []),
  ...(search.value ? [{ key: 'search', label: `Search: ${search.value}`, clear: () => { search.value = '' } }] : []),
  ...(routine.value ? [{ key: 'routine', label: 'Routine included', clear: () => { routine.value = false } }] : [])
])
function clearFilters() { for (const f of filters.value) f.clear() }
const limit = ref(80)
const query = computed(() => ({ group: group.value, routine: routine.value ? '1' : '0', tone: tone.value, login: login.value, period: period.value, search: debouncedSearch.value, limit: limit.value }))
const { data, error, refresh, status } = useFetch<EventsData>('/api/events', { query, lazy: true })
defineExpose({ refresh })

watch([group, routine, tone, login, period, debouncedSearch], () => {
  limit.value = 80
  openRow.value = null
})

const days = computed(() => {
  const out: { day: string, items: EventItem[] }[] = []
  for (const e of data.value?.items ?? []) {
    const last = out[out.length - 1]
    if (last && last.day === e.day) last.items.push(e)
    else out.push({ day: e.day, items: [e] })
  }
  return out
})
const more = computed(() => (data.value?.items.length ?? 0) >= limit.value && limit.value < 300)

const openRow = ref<number | null>(null)
const legend = ref(false)

const TONE: Record<Tone, { icon: string, dot: string }> = {
  success: { icon: 'bg-success/15 text-success', dot: 'bg-success' },
  info: { icon: 'bg-info/15 text-info', dot: 'bg-info' },
  warning: { icon: 'bg-warning/15 text-warning', dot: 'bg-warning' },
  error: { icon: 'bg-error/15 text-error', dot: 'bg-error' },
  neutral: { icon: 'bg-elevated text-muted', dot: 'bg-(--ui-text-dimmed)' }
}
const BADGE: Record<Tone, 'success' | 'info' | 'warning' | 'error' | 'neutral'> = {
  success: 'success', info: 'info', warning: 'warning', error: 'error', neutral: 'neutral'
}
function outcomeTone(o: string): Tone {
  return data.value?.outcomes[o]?.tone ?? 'neutral'
}
function spikes(e: EventItem): SpikeItem[] {
  return e.kind === 'candidate' ? (e.children ?? []) as SpikeItem[] : []
}
/** made, being made, on hold... as shares of the hour, for the bar under a spike row */
function bar(e: EventItem) {
  const ch = spikes(e)
  const order = ['made', 'making', 'flagged', 'failed', 'budget', 'skipped', 'gone']
  return order.map(o => ({ o, n: ch.filter(c => c.outcome === o).length })).filter(x => x.n)
}
function canOpen(e: EventItem) {
  return (e.children?.length ?? 0) > 1 || spikes(e).length > 0 || (e.data !== null && e.data !== undefined && e.data !== '')
}
function avatar(login: string) {
  return props.avatars?.[login] || undefined
}
</script>

<template>
  <section>
    <SectionTitle title="Recent events" icon="i-lucide-list">
      <UButton label="What these mean" icon="i-lucide-book-open" size="xs" color="neutral" variant="ghost" @click="legend = true" />
    </SectionTitle>

    <div class="mb-3 flex flex-wrap items-center gap-2">
      <UPopover :content="{ align: 'start' }">
        <UButton icon="i-lucide-list-filter" :label="filters.length ? `Filters (${filters.length})` : 'Filters'" color="neutral" variant="outline" aria-label="Filter recent events" />
        <template #content>
          <div class="grid w-72 max-w-[calc(100vw-2rem)] gap-4 overflow-y-auto overscroll-contain p-4" style="max-height: min(70dvh, calc(var(--reka-popover-content-available-height, 100dvh) - 5rem))">
            <p class="font-semibold">Filter recent events</p>
            <UFormField label="Event type"><USelect v-model="group" :items="groupItems" aria-label="Event type" class="w-full" /></UFormField>
            <UFormField label="Severity"><USelect v-model="tone" :items="toneItems" aria-label="Severity" class="w-full" /></UFormField>
            <UFormField label="Streamer"><USelect v-model="login" :items="streamerItems" aria-label="Event streamer" class="w-full" /></UFormField>
            <UFormField label="Time range"><USelect v-model="period" :items="periodItems" aria-label="Event time range" class="w-full" /></UFormField>
            <UFormField label="Search"><UInput v-model="search" placeholder="Find an event" aria-label="Search events" class="w-full" /></UFormField>
            <USwitch v-model="routine" label="Include routine checks" />
            <UButton v-if="filters.length" label="Clear filters" color="neutral" variant="soft" @click="clearFilters" />
          </div>
        </template>
      </UPopover>
      <FilterChip v-for="f in filters" :key="f.key" :label="f.label" @remove="f.clear" />
      <UButton v-if="filters.length > 1" label="Clear all" size="xs" variant="ghost" color="neutral" @click="clearFilters" />
    </div>
    <p class="mb-3 text-xs text-dimmed">Newest events first. {{ data?.scan_limited ? 'Searching the most recent 1,500 matching raw events. Narrow the time range or streamer for older details.' : 'Routine checks are hidden unless included.' }}</p>

    <LoadError v-if="error" :message="error.message" @retry="refresh()" />
    <USkeleton v-else-if="!data" class="h-48 rounded-xl" />
    <p v-else-if="!data.items.length" class="rounded-xl border border-dashed border-default p-4 text-sm text-muted">
      Nothing here yet{{ routine ? '' : ' (routine rows are hidden)' }}.
    </p>
    <div v-else class="space-y-4" :class="status === 'pending' && 'opacity-60'">
      <div v-for="d in days" :key="d.day">
        <p class="sticky top-[calc(3.5rem+env(safe-area-inset-top))] z-10 mb-1 bg-default/90 py-1 text-xs font-semibold uppercase tracking-wide text-muted backdrop-blur">
          {{ dayLabel(d.day) }}
        </p>
        <ol class="divide-y divide-default overflow-hidden rounded-xl border border-default">
          <li v-for="e in d.items" :key="e.id" class="bg-elevated/30">
            <component
              :is="canOpen(e) ? 'button' : 'div'"
              :type="canOpen(e) ? 'button' : undefined"
              class="flex w-full items-start gap-3 px-3 py-2.5 text-left"
              :class="canOpen(e) && 'hover:bg-elevated/70'"
              :aria-expanded="canOpen(e) ? openRow === e.id : undefined"
              @click="canOpen(e) && (openRow = openRow === e.id ? null : e.id)"
            >
              <span class="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-full" :class="TONE[e.tone].icon">
                <UIcon :name="e.icon" class="size-4" />
              </span>
              <div class="min-w-0 flex-1">
                <div class="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                  <span class="text-sm font-semibold">{{ e.title }}</span>
                  <span v-if="e.who" class="flex items-center gap-1 text-xs text-primary">
                    <UAvatar :src="avatar(e.login)" :alt="e.who" size="3xs" />{{ e.who }}
                  </span>
                  <UAvatarGroup v-else-if="e.logins?.length" size="3xs" :max="4">
                    <UAvatar v-for="l in e.logins" :key="l.login" :src="avatar(l.login)" :alt="l.who" />
                  </UAvatarGroup>
                </div>
                <p v-if="e.text" class="text-xs text-muted">
                  {{ e.text }}
                </p>
                <p v-if="e.logins && e.logins.length > 1" class="text-xs text-dimmed">
                  {{ e.logins.map(l => `${l.who} ${l.n}`).join(' · ') }}
                </p>
                <div v-if="bar(e).length" class="mt-1.5 flex h-1.5 max-w-64 overflow-hidden rounded-full bg-elevated">
                  <span
                    v-for="b in bar(e)"
                    :key="b.o"
                    :class="TONE[outcomeTone(b.o)].dot"
                    :style="{ width: `${(100 * b.n) / spikes(e).length}%` }"
                    :title="`${data.outcomes[b.o]?.label}: ${b.n}`"
                  />
                </div>
              </div>
              <div class="flex shrink-0 flex-col items-end gap-1">
                <span class="text-xs tabular-nums text-dimmed">{{ e.first && e.first !== e.time ? `${e.first} to ${e.time}` : e.time }}</span>
                <UButton
                  v-if="e.link"
                  :to="e.link"
                  label="Open"
                  trailing-icon="i-lucide-arrow-right"
                  size="xs"
                  color="neutral"
                  variant="soft"
                  @click.stop
                />
                <UIcon v-else-if="canOpen(e)" name="i-lucide-chevron-down" class="size-4 text-dimmed transition-transform" :class="openRow === e.id && 'rotate-180'" />
              </div>
            </component>

            <div v-if="openRow === e.id" class="border-t border-default bg-default/60 px-3 py-2">
              <ul v-if="spikes(e).length" class="divide-y divide-default">
                <li v-for="c in spikes(e)" :key="c.id" class="flex items-center gap-2 py-1.5 text-xs">
                  <span class="w-10 shrink-0 tabular-nums text-dimmed">{{ c.time }}</span>
                  <UAvatar :src="avatar(c.login)" :alt="c.who" size="3xs" />
                  <span class="w-24 truncate">{{ c.who }}</span>
                  <span class="w-12 shrink-0 tabular-nums font-semibold">{{ c.ratio }}x</span>
                  <UBadge
                    :label="data.outcomes[c.outcome]?.label ?? c.outcome"
                    :color="BADGE[outcomeTone(c.outcome)]"
                    variant="subtle"
                    size="sm"
                    class="min-w-0 truncate"
                  />
                  <span v-if="c.flags.length" class="hidden truncate text-dimmed sm:inline">{{ c.flags.join(', ') }}</span>
                  <span class="flex-1" />
                  <UButton v-if="c.link" :to="c.link" icon="i-lucide-arrow-right" size="xs" color="neutral" variant="ghost" square aria-label="Open clip" />
                </li>
              </ul>
              <div v-else-if="(e.children?.length ?? 0) > 1" class="space-y-2">
                <div v-for="c in e.children" :key="c.id">
                  <p class="text-xs font-semibold text-muted">
                    {{ c.time }}
                  </p>
                  <JsonView :value="'data' in c ? c.data : null" :toolbar="false" />
                </div>
              </div>
              <div v-else>
                <p class="mb-1 text-xs text-dimmed">
                  Raw details ({{ e.kind }})
                </p>
                <JsonView :value="e.data" />
              </div>
            </div>
          </li>
        </ol>
      </div>
      <div v-if="more" class="flex justify-center">
        <UButton label="Show older" icon="i-lucide-chevrons-down" color="neutral" variant="soft" :loading="status === 'pending'" @click="limit = Math.min(300, limit + 80)" />
      </div>
    </div>

    <UDrawer
      v-model:open="legend"
      :direction="wide ? 'right' : 'bottom'"
      title="What the events mean"
      description="Colors, kinds and the words they use, with this server's settings."
      :ui="{ content: wide ? 'w-[30rem] max-w-full' : 'max-h-[92dvh]' }"
    >
      <template #body>
        <div v-if="data" class="space-y-5 overflow-y-auto text-sm">
          <section>
            <h3 class="mb-2 text-xs font-semibold uppercase tracking-wide text-muted">
              Colors
            </h3>
            <ul class="grid grid-cols-2 gap-2">
              <li v-for="t in data.tones" :key="t.key" class="flex items-center gap-2">
                <span class="flex size-6 items-center justify-center rounded-full" :class="TONE[t.key].icon">
                  <span class="size-2 rounded-full" :class="TONE[t.key].dot" />
                </span>
                {{ t.label }}
              </li>
            </ul>
          </section>
          <section>
            <h3 class="mb-2 text-xs font-semibold uppercase tracking-wide text-muted">
              What happened to each chat spike
            </h3>
            <ul class="space-y-1.5">
              <li v-for="(o, k) in data.outcomes" :key="k" class="flex items-center gap-2">
                <span class="h-1.5 w-6 shrink-0 rounded-full" :class="TONE[o.tone].dot" />
                <span class="text-muted">{{ o.label }}</span>
              </li>
            </ul>
          </section>
          <section>
            <h3 class="mb-2 text-xs font-semibold uppercase tracking-wide text-muted">
              Words
            </h3>
            <dl class="space-y-3">
              <div v-for="g in data.glossary" :key="g.term" class="flex gap-3">
                <UIcon :name="g.icon" class="mt-0.5 size-4 shrink-0 text-primary" />
                <div>
                  <dt class="font-semibold">
                    {{ g.term }}
                  </dt>
                  <dd class="text-muted">
                    {{ g.text }}
                  </dd>
                </div>
              </div>
            </dl>
          </section>
          <section>
            <h3 class="mb-2 text-xs font-semibold uppercase tracking-wide text-muted">
              Routine rows
            </h3>
            <p class="text-muted">
              Services starting after a deploy, regular webcam checks, chat reconnects and disk checks that deleted only old
              recording pieces. They are hidden unless you switch on Show routine, so the list shows what needs a look.
            </p>
          </section>
        </div>
      </template>
    </UDrawer>
  </section>
</template>
