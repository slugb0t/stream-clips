<script setup lang="ts">
import type { Queue } from '~/utils/types'
import { dayLabel, withDownload } from '~/utils/text'

// The posting plan: copy the text, share or download the video, post it, then press Done.
const api = useApi()
const confirm = useConfirm()
const { copy, shareVideo, canShareFiles, sharing } = useShare()
const { data, error, refresh, status } = await useFetch<Queue>('/api/queue')
const ticked = ref<string[]>([])
const busy = ref<string | null>(null)

const awayLine = computed(() => {
  const a = data.value?.autopost
  if (!a || a.mode === 'off') return 'off, change it in Settings'
  const n = a.times.length
  const what = `${n} clip${n === 1 ? '' : 's'} a day at ${a.times.join(', ')}`
  return a.mode === 'always' ? `always, ${what}` : a.on ? `you count as away, ${what}` : `after ${a.away_after_h} h without a decision, ${what}`
})

function toggle(id: string, on: boolean | 'indeterminate') {
  ticked.value = on === true ? [...new Set([...ticked.value, id])] : ticked.value.filter(x => x !== id)
}

async function doneOne(id: string) {
  const ok = await confirm({ title: 'Posted it?', description: 'Done deletes the video files; caption, thumbnail and transcript stay.', confirmLabel: 'Done, delete video' })
  if (!ok) return
  busy.value = id
  const res = await api.post<{ ok: boolean, message: string }>(`/api/posts/${encodeURIComponent(id)}`, { action: 'done' })
  busy.value = null
  if (res?.ok) {
    api.done(res.message)
    ticked.value = ticked.value.filter(x => x !== id)
    refresh()
  }
}

async function doneTicked() {
  const n = ticked.value.length
  const ok = await confirm({ title: `Mark ${n} clip${n === 1 ? '' : 's'} done?`, description: 'This deletes their video files.', confirmLabel: 'Done, delete videos' })
  if (!ok) return
  busy.value = 'bulk'
  const res = await api.post<{ ok: boolean, results: { id: string, ok: boolean, message: string }[] }>('/api/queue/done', { ids: ticked.value })
  busy.value = null
  if (res) {
    const good = res.results.filter(r => r.ok).length
    api.done(`${good} of ${res.results.length} done`)
    ticked.value = []
    refresh()
  }
}
</script>

<template>
  <div :class="ticked.length ? 'pb-20' : ''">
    <PageHeader title="Queue" :subtitle="data ? data.autopost.on ? `Automatic schedule: ${data.min_per_day} posts a day` : data.goal_enabled ? `Goal: ${data.min_per_day} to ${data.max_per_day} posts a day` : 'Post at your own pace. No daily goal.' : ''">
      <template #right>
        <UButton icon="i-lucide-refresh-cw" color="neutral" variant="ghost" square :loading="status === 'pending'" aria-label="Refresh" @click="refresh()" />
      </template>
    </PageHeader>
    <PageBody>
      <LoadError v-if="error" :message="error.message" @retry="refresh()" />
      <template v-else-if="data">
        <NuxtLink to="/settings" class="flex items-center gap-3 rounded-xl border border-default bg-elevated/40 p-3 text-sm hover:bg-elevated">
          <UIcon name="i-lucide-plane" class="size-4 shrink-0 text-muted" />
          <span class="min-w-0 flex-1">Posting while away: <span class="text-muted">{{ awayLine }}</span></span>
          <UBadge :label="data.autopost.mode === 'off' ? 'Off' : data.autopost.on ? 'On now' : 'Waiting'" :color="data.autopost.mode === 'off' ? 'neutral' : data.autopost.on ? 'success' : 'warning'" variant="subtle" size="sm" />
          <UIcon name="i-lucide-chevron-right" class="size-4 shrink-0 text-muted" />
        </NuxtLink>
        <p class="text-sm text-muted">
          <span v-if="data.autopick_at">If fewer than {{ data.min_per_day }} are approved by {{ data.autopick_at }}, the best drafts are auto-picked.</span>
          After posting, press <b>Done</b>: the clip leaves this list and its video files are deleted.
          <span v-if="data.auto_on.length">{{ data.auto_on.join(' and ') }} post at the slot by themselves, also after Done; the video is kept until then.</span>
          <NuxtLink to="/posts?status=posted" class="text-primary">{{ data.done_7d }} done in the last 7 days</NuxtLink>.
        </p>

        <section v-for="d in data.days" :key="d.day">
          <SectionTitle :title="d.label === 'Today' ? 'Today' : d.day === 'unplanned' ? 'Not planned' : dayLabel(d.day)" icon="i-lucide-calendar">
            <span class="text-xs text-muted">{{ d.items.length }} clip{{ d.items.length === 1 ? '' : 's' }}</span>
          </SectionTitle>
          <div class="grid grid-cols-1 gap-3 md:grid-cols-2">
            <div v-for="it in d.items" :key="it.id" class="flex gap-3 rounded-xl border border-default bg-elevated/40 p-3">
              <NuxtLink :to="`/p/${encodeURIComponent(it.id)}`" class="flex-none">
                <img :src="it.thumb" alt="" loading="lazy" class="aspect-[9/16] w-24 rounded-lg bg-black object-cover">
              </NuxtLink>
              <div class="min-w-0 flex-1 space-y-2">
                <div class="flex items-start gap-2">
                  <UCheckbox :model-value="ticked.includes(it.id)" class="mt-0.5" @update:model-value="v => toggle(it.id, v)" />
                  <div class="min-w-0 flex-1">
                    <p class="text-sm">
                      <span class="font-bold">{{ it.slot || 'unplanned' }}</span> {{ it.login }}
                    </p>
                    <div class="mt-1 flex flex-wrap gap-1">
                      <UBadge :label="it.states.join(', ') || it.status_label" color="neutral" variant="subtle" size="sm" />
                      <UBadge v-if="it.due" label="slot passed" color="warning" variant="subtle" size="sm" />
                      <UBadge v-if="it.best_on" :label="`does best on ${it.best_on}`" color="primary" variant="subtle" size="sm" icon="i-lucide-chart-no-axes-column" />
                    </div>
                  </div>
                </div>
                <div class="rounded-lg bg-muted/60 p-2 text-xs">
                  <p class="line-clamp-4 whitespace-pre-wrap">{{ it.text }}</p>
                </div>
                <div class="flex flex-wrap gap-1.5">
                  <UButton icon="i-lucide-copy" label="Copy text" color="neutral" variant="soft" size="sm" @click="copy(it.text)" />
                  <UButton v-if="canShareFiles" icon="i-lucide-share-2" :label="sharing === it.video ? 'Preparing...' : 'Share'" :loading="sharing === it.video" color="neutral" variant="soft" size="sm" @click="shareVideo(it.video, it.download_name)" />
                  <UButton :to="withDownload(it.video)" external icon="i-lucide-download" color="neutral" variant="soft" size="sm" square aria-label="Download" />
                  <UButton icon="i-lucide-circle-check" label="Done" size="sm" :loading="busy === it.id" @click="doneOne(it.id)" />
                </div>
              </div>
            </div>
          </div>
        </section>
        <div v-if="!data.days.length" class="rounded-xl border border-dashed border-default p-8 text-center text-muted">
          <UIcon name="i-lucide-calendar-x" class="mx-auto mb-2 size-8" />
          Nothing planned yet. Approve clips on Posts.
          <div class="mt-3">
            <UButton to="/posts" label="Review drafts" icon="i-lucide-clapperboard" />
          </div>
        </div>
      </template>
      <div v-else class="grid grid-cols-1 gap-3 md:grid-cols-2">
        <USkeleton v-for="i in 4" :key="i" class="h-44 rounded-xl" />
      </div>
    </PageBody>

    <div
      v-if="ticked.length"
      class="fixed inset-x-0 bottom-[calc(4rem+env(safe-area-inset-bottom))] z-40 border-t border-default bg-default/90 backdrop-blur lg:bottom-0 lg:left-60"
    >
      <div class="mx-auto flex max-w-6xl items-center gap-2 px-4 py-2.5">
        <UButton label="Clear" color="neutral" variant="ghost" @click="ticked = []" />
        <UButton
          :label="`Done for ${ticked.length} ticked clip${ticked.length === 1 ? '' : 's'}`"
          icon="i-lucide-circle-check"
          class="flex-1 justify-center"
          size="lg"
          :loading="busy === 'bulk'"
          @click="doneTicked"
        />
      </div>
    </div>
  </div>
</template>
