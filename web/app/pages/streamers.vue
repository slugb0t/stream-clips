<script setup lang="ts">
import type { Streamer, Streamers } from '~/utils/types'
import { hoursMinutes } from '~/utils/text'

// Who gets recorded: favorite / auto / never, record instead of someone, stop for this stream,
// and what your judgments do to each streamer's clip budget and recording time.
const api = useApi()
const confirm = useConfirm()
const { data, error, refresh, status } = await useFetch<Streamers>('/api/streamers')
const busy = ref<string | null>(null)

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
      </template>
    </PageHeader>
    <PageBody>
      <LoadError v-if="error" :message="error.message" @retry="refresh()" />
      <template v-else-if="data">
        <p class="text-sm text-muted">
          <b>Favorite</b> streamers get a slot first whenever they play GTA VI; <b>Never</b> is never recorded.
          "Record instead" and "Stop for this stream" last until that stream ends. Changes apply within about {{ data.poll_s }} seconds.
        </p>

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
  </div>
</template>
