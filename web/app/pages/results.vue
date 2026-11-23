<script setup lang="ts">
import type { ResultClip, ResultGroup, Results } from '~/utils/types'
import { ago, compact } from '~/utils/text'

// How posted clips did: per platform, which kinds of clips do well, the best and worst, and
// what still needs its numbers. Numbers are added on each clip's page.
const days = ref('30')
const platform = ref('all')
const query = computed(() => ({ days: days.value, platform: platform.value === 'all' ? '' : platform.value }))
const { data, error, refresh, status } = await useFetch<Results>('/api/results', { query })

const DAYS = [{ label: '7 days', value: '7' }, { label: '30 days', value: '30' }, { label: 'All', value: 'all' }]
const platformItems = computed(() => [{ label: 'All platforms', value: 'all' }, ...(data.value?.platforms ?? []).map(p => ({ label: p.label, value: p.key }))])
const GROUPS: { key: keyof Results['groups'], title: string, icon: string }[] = [
  { key: 'streamer', title: 'By streamer', icon: 'i-lucide-radio-tower' },
  { key: 'category', title: 'By category', icon: 'i-lucide-gamepad-2' },
  { key: 'tag', title: 'By your tags', icon: 'i-lucide-tags' },
  { key: 'length', title: 'By length', icon: 'i-lucide-timer' },
  { key: 'spike', title: 'By chat reaction', icon: 'i-lucide-messages-square' },
  { key: 'time', title: 'By posting time', icon: 'i-lucide-clock' }
]
const groups = computed(() => GROUPS.map(g => ({ ...g, rows: data.value?.groups[g.key] ?? [] })).filter(g => g.rows.length))

function barWidth(rows: ResultGroup[], r: ResultGroup) {
  const max = Math.max(...rows.map(x => x.median_views), 1)
  return `${Math.max(2, Math.round(100 * r.median_views / max))}%`
}
function lift(r: ResultGroup) {
  return r.lift === null ? '' : `${r.lift.toFixed(1)}x typical`
}
function platformsLine(c: ResultClip) {
  return c.platforms.map(p => `${p.label} ${compact(p.views)}${p.hold !== null ? `, watched ${p.hold}%` : ''}`).join(' · ')
}
const label = (key: string) => data.value?.platforms.find(p => p.key === key)?.label ?? key
const empty = computed(() => !!data.value && !data.value.clips)
</script>

<template>
  <div>
    <PageHeader title="Results" subtitle="How posted clips did">
      <template #right>
        <UButton icon="i-lucide-refresh-cw" color="neutral" variant="ghost" square :loading="status === 'pending'" aria-label="Refresh" @click="refresh()" />
      </template>
    </PageHeader>
    <PageBody>
      <div class="flex flex-wrap items-center gap-2">
        <UTabs v-model="days" :items="DAYS" :content="false" size="sm" class="min-w-0" />
        <USelect v-model="platform" :items="platformItems" class="w-44 max-w-full" />
      </div>

      <LoadError v-if="error" :message="error.message" @retry="refresh()" />
      <template v-else-if="data">
        <UAlert
          v-if="data.steering.active"
          color="success"
          variant="subtle"
          icon="i-lucide-target"
          title="Results steer clip making"
          :description="`${data.steering.counted} posted clips have settled numbers. They shape each streamer's clip budget, recording time and ranking, and the caption model sees what did best and worst.`"
        />
        <UAlert
          v-else
          color="info"
          variant="subtle"
          icon="i-lucide-target"
          :title="`${data.steering.counted} of ${data.steering.min} clips needed`"
          :description="`Once ${data.steering.min} posted clips have numbers from at least ${Math.round(data.steering.min_age_h / 24)} days after posting, results start to steer clip budgets, ranking and captions.`"
        />

        <section v-if="data.due.length">
          <SectionTitle title="Add how it did" icon="i-lucide-bell">
            <UBadge :label="String(data.due.length)" color="primary" variant="subtle" />
          </SectionTitle>
          <p v-if="data.auto_platforms.length" class="text-xs text-muted">
            {{ data.auto_platforms.map(label).join(' and ') }} numbers come in from Meta by themselves; only clips posted elsewhere by hand are listed.
          </p>
          <div class="divide-y divide-default overflow-hidden rounded-xl border border-default">
            <NuxtLink
              v-for="d in data.due"
              :key="d.id"
              :to="`/p/${encodeURIComponent(d.id)}?stats=1`"
              class="flex items-center gap-3 px-3 py-2 hover:bg-elevated"
            >
              <img v-if="d.thumb" :src="d.thumb" alt="" class="h-14 w-8 shrink-0 rounded object-cover">
              <div class="min-w-0 flex-1">
                <p class="truncate font-medium">{{ d.login }}</p>
                <p class="truncate text-xs text-muted">
                  Posted {{ ago(d.posted_at) }}<span v-if="d.platforms.length"> · needs {{ d.platforms.map(label).join(', ') }} numbers</span>
                  <span v-if="d.early"> · only early numbers so far</span>
                </p>
              </div>
              <UIcon name="i-lucide-chevron-right" class="size-4 shrink-0 text-muted" />
            </NuxtLink>
          </div>
        </section>

        <div v-if="empty" class="rounded-xl border border-dashed border-default p-6 text-center text-sm text-muted">
          No numbers yet. Open a posted clip (Posts, Posted tab) and press <b>Add numbers</b>: pick screenshots of the post or type the numbers.
        </div>

        <template v-else>
          <div class="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <div v-for="t in data.tiles" :key="t.key" class="rounded-xl border border-default bg-elevated/60 p-3">
              <div class="text-xs font-medium text-muted">
                {{ t.label }}
              </div>
              <div class="mt-1 font-display text-2xl font-extrabold">
                {{ compact(t.views) }}
              </div>
              <div class="text-xs text-muted">
                views on {{ t.clips }} clip{{ t.clips === 1 ? '' : 's' }}, typical {{ compact(t.median_views) }}
              </div>
              <div class="text-xs text-muted">
                {{ t.engagement.toFixed(1) }}% engaged<span v-if="t.compared"> · most views on {{ t.best }} of {{ t.compared }}</span>
              </div>
            </div>
          </div>

          <section v-if="groups.length">
            <SectionTitle title="What works" icon="i-lucide-sparkles" />
            <p class="mb-3 text-xs text-muted">
              Typical views per clip, against all {{ data.counted }} clips with settled numbers ({{ compact(data.overall_median_views) }}).
              Clips younger than {{ Math.round(data.steering.min_age_h / 24) }} days are left out here. Fewer than 3 clips is too few to tell.
            </p>
            <div class="grid grid-cols-1 gap-3 lg:grid-cols-2">
              <div v-for="g in groups" :key="g.key" class="rounded-xl border border-default bg-elevated/40 p-3">
                <p class="mb-2 flex items-center gap-1.5 text-sm font-semibold">
                  <UIcon :name="g.icon" class="size-4 text-muted" />
                  {{ g.title }}
                </p>
                <ul class="space-y-2">
                  <li
                    v-for="r in g.rows"
                    :key="r.name"
                    :class="r.enough ? '' : 'opacity-50'"
                    :title="`${r.name}: ${r.clips} clip${r.clips === 1 ? '' : 's'}, typical ${compact(r.median_views)} views, result ${r.score} of 100`"
                  >
                    <div class="flex items-baseline gap-2 text-sm">
                      <span class="min-w-0 flex-1 truncate">{{ r.name }}</span>
                      <span class="shrink-0 tabular-nums">{{ compact(r.median_views) }}</span>
                      <span class="w-20 shrink-0 text-right text-xs tabular-nums text-muted">{{ r.enough ? lift(r) : 'too few' }}</span>
                    </div>
                    <div class="mt-1 flex items-center gap-2">
                      <div class="h-1.5 min-w-0 flex-1 rounded-full bg-accented/40">
                        <div class="h-1.5 rounded-full bg-primary" :style="{ width: barWidth(g.rows, r) }" />
                      </div>
                      <span class="w-14 shrink-0 text-right text-xs tabular-nums text-muted">{{ r.clips }} clip{{ r.clips === 1 ? '' : 's' }}</span>
                    </div>
                  </li>
                </ul>
              </div>
            </div>
          </section>

          <section v-for="part in [{ key: 'top', title: 'Did best', icon: 'i-lucide-trophy', rows: data.top }, { key: 'bottom', title: 'Did worst', icon: 'i-lucide-thumbs-down', rows: data.bottom }, { key: 'recent', title: 'Every posted clip with numbers', icon: 'i-lucide-list', rows: data.recent }]" :key="part.key">
            <template v-if="part.rows.length">
              <SectionTitle :title="part.title" :icon="part.icon" />
              <div class="divide-y divide-default overflow-hidden rounded-xl border border-default">
                <NuxtLink
                  v-for="c in part.rows"
                  :key="c.id"
                  :to="`/p/${encodeURIComponent(c.id)}`"
                  class="flex items-center gap-3 px-3 py-2 hover:bg-elevated"
                >
                  <img v-if="c.thumb" :src="c.thumb" alt="" class="h-14 w-8 shrink-0 rounded object-cover">
                  <div class="min-w-0 flex-1">
                    <p class="flex items-baseline gap-2">
                      <span class="truncate font-medium">{{ c.login }}</span>
                      <span class="shrink-0 font-display font-bold">{{ compact(c.views) }}</span>
                      <span class="shrink-0 text-xs text-muted">views</span>
                    </p>
                    <p class="truncate text-xs text-muted">
                      {{ c.caption || c.category }}
                    </p>
                    <p class="truncate text-xs text-muted">
                      {{ platformsLine(c) }}<span v-if="c.score !== null"> · result {{ c.score }} of 100</span>
                      <span v-if="c.platforms.some(p => !p.counted)"> · early</span>
                    </p>
                  </div>
                </NuxtLink>
              </div>
            </template>
          </section>
        </template>
      </template>
    </PageBody>
  </div>
</template>
