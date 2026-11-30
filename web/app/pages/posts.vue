<script setup lang="ts">
import { usePostView } from '~/composables/usePostView'
import type { PostFilters, PostItem, PostsList } from '~/utils/types'
import { errorText, filterQuery, filtersFrom } from '~/utils/text'

// Clips that get captions and get posted. Filters live in the URL and are remembered in this
// browser, so a clip's Previous / Next follow the list you came from.
const route = useRoute()
const router = useRouter()
const { preferred } = usePostView()
if (import.meta.client && route.query.view !== 'grid' && preferred() === 'feed') {
  await navigateTo({ path: '/feed', query: route.query }, { replace: true })
}
const filters = reactive<PostFilters>(filtersFrom(route.query, savedFilters()))
const list = ref<PostsList | null>(null)
const items = ref<PostItem[]>([])
const loading = ref(false)
const error = ref('')

const TABS = [
  { key: 'review', label: 'To review' }, { key: 'held', label: 'Held back' }, { key: 'approved', label: 'Approved' }, { key: 'auto_picked', label: 'Auto-picked' },
  { key: 'posted', label: 'Posted' }, { key: 'rejected', label: 'Rejected' }, { key: 'undrafted', label: 'No draft yet' }, { key: 'all', label: 'All' }
]
const SORTS = [
  { label: 'Best score', value: 'score' }, { label: 'Newest', value: 'new' }, { label: 'Chat spike', value: 'chat' },
  { label: 'Most chatters', value: 'chatters' }, { label: 'Model rating', value: 'rating' }, { label: 'Shortest', value: 'short' }
]

async function load(more = false) {
  loading.value = true
  error.value = ''
  try {
    const res = await $fetch<PostsList>('/api/posts', { query: { ...filterQuery(filters), offset: more ? items.value.length : 0 } })
    list.value = res
    items.value = more ? [...items.value, ...res.items] : res.items
  } catch (e) {
    error.value = errorText(e)
  } finally {
    loading.value = false
  }
}

watch(filters, () => {
  saveFilters(filters)
  router.replace({ query: filterQuery(filters) })
  load()
})
saveFilters(filters)
load()

const streamerItems = computed(() => [{ label: 'All streamers', value: 'all' }, ...(list.value?.logins ?? []).map(l => ({ label: l, value: l }))])
const channel = computed({
  get: () => filters.channel || 'all',
  set: (v: string) => { filters.channel = v === 'all' ? '' : v }
})
const custom = computed(() => Object.keys(filterQuery(filters)).length > 0)

function reset() {
  Object.assign(filters, { status: 'review', channel: '', sort: 'score' })
}
</script>

<template>
  <div>
    <PageHeader title="Posts" :subtitle="list ? `${list.counts[filters.status] ?? items.length} clips` : ''">
      <template #right>
        <PostViewSwitch current="grid" :filters="filters" />
        <UButton icon="i-lucide-refresh-cw" color="neutral" variant="ghost" square :loading="loading" aria-label="Refresh" @click="load()" />
      </template>
      <template #below>
        <div class="mx-auto max-w-6xl space-y-2 px-4 pb-3">
          <div class="no-scrollbar -mx-4 overflow-x-auto px-4">
            <div class="flex w-max gap-1.5">
              <UButton
                v-for="t in TABS"
                :key="t.key"
                size="sm"
                :color="filters.status === t.key ? 'primary' : 'neutral'"
                :variant="filters.status === t.key ? 'solid' : 'soft'"
                @click="filters.status = t.key"
              >
                {{ t.label }}
                <span v-if="list?.counts[t.key]" class="rounded-full bg-black/20 px-1.5 text-[11px] font-bold">{{ list.counts[t.key] }}</span>
              </UButton>
            </div>
          </div>
          <div class="flex gap-2">
            <USelect v-model="channel" :items="streamerItems" icon="i-lucide-user" class="min-w-0 flex-1 sm:w-48 sm:flex-none" />
            <USelect v-model="filters.sort" :items="SORTS" icon="i-lucide-arrow-down-wide-narrow" class="min-w-0 flex-1 sm:w-48 sm:flex-none" />
            <UButton v-if="custom" icon="i-lucide-x" color="neutral" variant="ghost" square aria-label="Reset filters" @click="reset" />
          </div>
        </div>
      </template>
    </PageHeader>
    <PageBody>
      <LoadError v-if="error" :message="error" @retry="load()" />
      <p v-if="list?.shortlist && filters.status === 'review'" class="text-sm text-muted">
        The best {{ list.shortlist.per_day }} clips of each day by score, a few per streamer and one per moment. Clips you already decided count, so the list does not refill.
        <ULink v-if="list.counts.held" class="text-primary" @click="filters.status = 'held'">{{ list.counts.held }} more held back</ULink>
      </p>
      <p v-else-if="list?.shortlist && filters.status === 'held'" class="text-sm text-muted">
        Drafts that did not make their day's best. You can still approve them; otherwise they are cleaned up like any unreviewed clip.
      </p>
      <div v-if="items.length" class="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5">
        <ClipCard v-for="it in items" :key="it.id" :item="it" />
      </div>
      <div v-else-if="loading" class="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5">
        <USkeleton v-for="i in 6" :key="i" class="aspect-[9/16] rounded-xl" />
      </div>
      <div v-else-if="!error" class="rounded-xl border border-dashed border-default p-8 text-center text-muted">
        <UIcon name="i-lucide-inbox" class="mx-auto mb-2 size-8" />
        <h2 class="font-display font-bold text-default">{{ custom ? 'No clips match these filters' : 'No drafts yet' }}</h2>
        <p class="mx-auto mt-2 max-w-md text-sm">
          {{ custom ? 'Try another status or streamer, or reset the filters.' : 'Drafts appear after a watched streamer goes live and automation creates your first clips. Check Settings for setup and automation controls.' }}
        </p>
        <UButton v-if="custom" label="Reset filters" icon="i-lucide-filter-x" class="mt-4" @click="reset" />
        <UButton v-else to="/settings#connections" label="Open Settings" icon="i-lucide-settings" class="mt-4" />
      </div>
      <UButton
        v-if="list?.more"
        label="Load more"
        color="neutral"
        variant="soft"
        block
        size="lg"
        :loading="loading"
        @click="load(true)"
      />
    </PageBody>
  </div>
</template>
