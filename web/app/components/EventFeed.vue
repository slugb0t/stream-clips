<script setup lang="ts">
import type { EventItem, EventsData, SpikeItem, Tone } from '~/utils/types'
import { useMediaQuery } from '@vueuse/core'
import { dayLabel } from '~/utils/text'

// What happened lately, in plain words: one row per event, chat spikes and disk clean-ups one row
// per hour. Filter by kind, show the routine rows (services starting, regular checks), and open a
// row for its clips or the raw details. "What these mean" explains the words and colors.
const props = defineProps<{ avatars?: Record<string, string> }>()

const wide = useMediaQuery('(min-width: 1024px)')
const group = ref('')
const routine = ref(false)
const limit = ref(80)
const query = computed(() => ({ group: group.value, routine: routine.value ? '1' : '0', limit: limit.value }))
const { data, error, refresh, status } = useFetch<EventsData>('/api/events', { query, lazy: true })
defineExpose({ refresh })

watch([group, routine], () => {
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
const total24h = computed(() => (data.value?.groups ?? []).reduce((n, g) => n + g.n_24h, 0))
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

    <div class="mb-2 flex flex-wrap items-center gap-1.5">
      <UButton
        size="xs"
        :variant="group === '' ? 'soft' : 'ghost'"
        :color="group === '' ? 'primary' : 'neutral'"
        :label="`All${total24h ? ` · ${total24h}` : ''}`"
        @click="group = ''"
      />
      <UButton
        v-for="g in data?.groups ?? []"
        :key="g.key"
        size="xs"
        :icon="g.icon"
        :variant="group === g.key ? 'soft' : 'ghost'"
        :color="group === g.key ? 'primary' : 'neutral'"
        :label="g.n_24h ? `${g.label} · ${g.n_24h}` : g.label"
        @click="group = group === g.key ? '' : g.key"
      />
      <span class="flex-1" />
      <USwitch v-model="routine" size="sm" :label="routine ? 'Routine shown' : `Show routine${data?.hidden_routine ? ` (${data.hidden_routine} hidden)` : ''}`" />
    </div>
    <p class="mb-2 text-xs text-dimmed">
      Numbers next to each kind: rows in the last 24 h, not counting routine ones.
    </p>

    <LoadError v-if="error" :message="error.message" @retry="refresh()" />
    <USkeleton v-else-if="!data" class="h-48 rounded-xl" />
    <p v-else-if="!data.items.length" class="rounded-xl border border-dashed border-default p-4 text-sm text-muted">
      Nothing here yet{{ routine ? '' : ' (routine rows are hidden)' }}.
    </p>
    <div v-else class="space-y-4" :class="status === 'pending' && 'opacity-60'">
      <div v-for="d in days" :key="d.day">
        <p class="sticky top-0 z-10 mb-1 bg-default/90 py-1 text-xs font-semibold uppercase tracking-wide text-muted backdrop-blur">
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
