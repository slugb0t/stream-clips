<script setup lang="ts">
import type { Candidate } from '~/utils/types'
import { ago, dayTime, errorText, loginOf } from '~/utils/text'

// The pilot's clip review: watch, tick what is good or bad, rate; then the next (older) clip.
definePageMeta({ detail: true })

const route = useRoute()
const router = useRouter()
const api = useApi()
const id = computed(() => String(route.params.id))
const channel = computed(() => (typeof route.query.channel === 'string' ? route.query.channel : ''))
const cand = ref<Candidate | null>(null)
const loadError = ref('')
const ticked = ref<string[]>([])
const note = ref('')
const busy = ref<string | null>(null)

async function load() {
  loadError.value = ''
  try {
    const c = await $fetch<Candidate>(`/api/candidates/${encodeURIComponent(id.value)}`, { query: channel.value ? { channel: channel.value } : {} })
    cand.value = c
    ticked.value = [...c.tags.ticked]
    note.value = ''
  } catch (e) {
    loadError.value = errorText(e)
  }
}
watch(id, () => {
  cand.value = null
  load()
}, { immediate: true })

function go(to: string | null | undefined) {
  if (to) router.replace({ path: `/c/${encodeURIComponent(to)}`, query: channel.value ? { channel: channel.value } : {} })
}

async function rate(verdict: string) {
  if (!cand.value || busy.value) return
  busy.value = verdict
  const res = await api.post<{ ok: boolean, message: string }>(`/api/candidates/${encodeURIComponent(id.value)}/review`, {
    verdict, tags: ticked.value, note: note.value, opened_at: cand.value.opened_at, filters: { channel: channel.value }
  })
  busy.value = null
  if (!res?.ok) return
  api.done(res.message)
  if (cand.value.next) go(cand.value.next)
  else router.replace('/review')
}

async function story() {
  busy.value = 'story'
  const res = await api.post<{ ok: boolean, message: string, id: string }>(`/api/candidates/${encodeURIComponent(id.value)}/story`, {})
  busy.value = null
  if (res?.ok) {
    api.done(res.message)
    go(res.id)
  }
}

const page = ref<HTMLElement | null>(null)
useClipNav(page, {
  next: () => go(cand.value?.next),
  prev: () => go(cand.value?.newer),
  keys: { a: () => rate('accept'), r: () => rate('reject'), u: () => rate('unsure') }
})
</script>

<template>
  <div ref="page" class="pb-[calc(5rem+env(safe-area-inset-bottom))]">
    <PageHeader
      :title="cand?.login || loginOf(id)"
      :subtitle="cand ? `${dayTime(cand.media_onset)} · ${Math.round(cand.duration_s)}s · ${cand.status}` : ''"
      back="/review"
    >
      <template #right>
        <UButton icon="i-lucide-chevron-left" color="neutral" variant="ghost" square :disabled="!cand?.newer" aria-label="Newer clip" @click="go(cand?.newer)" />
        <UButton icon="i-lucide-chevron-right" color="neutral" variant="ghost" square :disabled="!cand?.next" aria-label="Older clip" @click="go(cand?.next)" />
      </template>
    </PageHeader>
    <PageBody>
      <LoadError v-if="loadError" :message="loadError" @retry="load()" />
      <div v-if="cand" class="grid grid-cols-1 gap-6 lg:grid-cols-[minmax(0,420px)_minmax(0,1fr)]">
        <div class="space-y-3 lg:sticky lg:top-20 lg:self-start">
          <template v-if="cand.files">
            <ClipVideo :src="cand.files.video" :poster="cand.files.thumb" />
            <div class="flex flex-wrap justify-center gap-1.5">
              <UButton v-if="cand.has_post" :to="`/p/${encodeURIComponent(cand.id)}`" icon="i-lucide-clapperboard" label="Open in Posts" color="primary" variant="soft" size="sm" />
              <UButton :to="`${cand.files.video}?download=1`" external icon="i-lucide-download" label="Captioned" color="neutral" variant="soft" size="sm" />
              <UButton :to="`${cand.files.clean}?download=1`" external icon="i-lucide-download" label="Clean" color="neutral" variant="soft" size="sm" />
              <UButton :to="cand.files.srt" target="_blank" external label="SRT" color="neutral" variant="ghost" size="sm" />
              <UButton :to="cand.files.post_text" target="_blank" external label="Post text" color="neutral" variant="ghost" size="sm" />
              <UButton :to="cand.files.snippet" target="_blank" external label="Source snippet" color="neutral" variant="ghost" size="sm" />
            </div>
            <UButton v-if="cand.story" label="Render 60 to 90 s story version" icon="i-lucide-film" color="neutral" variant="outline" block :loading="busy === 'story'" @click="story" />
          </template>
          <UAlert
            v-else
            color="warning"
            variant="subtle"
            icon="i-lucide-video-off"
            :description="cand.purged_at ? `Video files deleted by clean-up (${cand.purge_note}, ${ago(cand.purged_at)}).` : `Not rendered: ${cand.status} ${cand.status_reason}`"
          />
        </div>

        <div class="min-w-0 space-y-5">
          <section>
            <SectionTitle title="Rate" icon="i-lucide-thumbs-up" />
            <TagChips v-model="ticked" :good="cand.tags.good" :bad="cand.tags.bad" />
            <UTextarea v-model="note" autoresize :rows="1" placeholder="Note (optional)" class="mt-3 w-full" />
            <ul v-if="cand.reviews.length" class="mt-3 space-y-1 text-xs text-muted">
              <li v-for="(r, i) in cand.reviews" :key="i">
                {{ ago(r.t) }}: <b class="text-default">{{ r.label }}</b> {{ r.text }}<span v-if="r.page === 'posts'"> (on Posts)</span>
              </li>
            </ul>
          </section>
          <div class="space-y-2">
            <FoldSection title="Transcript" icon="i-lucide-scroll-text" default-open>
              <p>{{ cand.transcript || 'none' }}</p>
            </FoldSection>
            <FoldSection title="Details" icon="i-lucide-info">
              <dl class="space-y-2">
                <div v-for="d in cand.details" :key="d.label">
                  <dt class="text-xs font-semibold text-muted">
                    {{ d.label }}
                  </dt>
                  <dd class="break-words">
                    {{ d.value || '-' }}
                  </dd>
                </div>
              </dl>
            </FoldSection>
            <FoldSection title="Chat around the spike" icon="i-lucide-message-square" :count="cand.chat.length">
              <ChatLog :lines="cand.chat" />
            </FoldSection>
          </div>
        </div>
      </div>
      <USkeleton v-else-if="!loadError" class="mx-auto aspect-[9/16] h-[62dvh] max-w-full rounded-2xl" />
    </PageBody>

    <div v-if="cand" class="fixed inset-x-0 bottom-0 z-40 border-t border-default bg-default/90 pb-[env(safe-area-inset-bottom)] backdrop-blur lg:left-60">
      <div class="mx-auto flex max-w-6xl gap-2 px-4 py-2.5">
        <UButton label="Bad clip" icon="i-lucide-thumbs-down" color="error" variant="soft" size="lg" class="flex-1 justify-center" :loading="busy === 'reject'" @click="rate('reject')" />
        <UButton label="Not sure" color="neutral" variant="outline" size="lg" class="flex-1 justify-center" :loading="busy === 'unsure'" @click="rate('unsure')" />
        <UButton label="Good clip" icon="i-lucide-thumbs-up" color="success" size="lg" class="flex-1 justify-center" :loading="busy === 'accept'" @click="rate('accept')" />
      </div>
    </div>
  </div>
</template>
