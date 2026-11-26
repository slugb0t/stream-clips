<script setup lang="ts">
import { useMediaQuery } from '@vueuse/core'
import type { ReportFile, ReportSummary } from '~/utils/types'
import { dayTime, errorText } from '~/utils/text'

// One row per report (day-3.md and day-3.json are one report). A row opens a side pane (a bottom
// sheet on a phone) with the report as a page and its data as a tree, instead of a new tab.
const { data, error, refresh, status } = await useFetch<{ items: ReportFile[] }>('/api/reports')
const route = useRoute()
const router = useRouter()
const wide = useMediaQuery('(min-width: 1024px)')

interface Report { key: string, folder: string, stem: string, md?: ReportFile, json?: ReportFile, html?: ReportFile, mtime: number, summary: ReportSummary | null }

function titleOf(stem: string) {
  const day = stem.match(/^day-(\d+)$/)
  if (day) return `Day ${day[1]}`
  if (stem === 'to-date') return 'Pilot so far'
  return stem.replace(/[-_]+/g, ' ').replace(/^./, c => c.toUpperCase())
}
function folderTitle(folder: string) {
  const m = folder.match(/^pilot-(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})$/)
  return m ? `Pilot run started ${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]}` : folder || 'Reports'
}

const groups = computed(() => {
  const byKey = new Map<string, Report>()
  for (const f of data.value?.items ?? []) {
    const stem = f.name.replace(/\.[^.]+$/, '')
    const key = `${f.folder}/${stem}`
    const r = byKey.get(key) ?? { key, folder: f.folder, stem, mtime: 0, summary: null }
    if (f.kind === 'md' || f.kind === 'json' || f.kind === 'html') r[f.kind] = f
    r.mtime = Math.max(r.mtime, f.mtime)
    if (f.summary) r.summary = f.summary
    byKey.set(key, r)
  }
  const out = new Map<string, Report[]>()
  for (const r of byKey.values()) out.set(r.folder, [...(out.get(r.folder) ?? []), r])
  return [...out.entries()]
    .sort((a, b) => b[0].localeCompare(a[0]))
    .map(([folder, list]) => ({ folder, title: folderTitle(folder), list: list.sort((a, b) => b.stem.localeCompare(a.stem, undefined, { numeric: true })) }))
})
const all = computed(() => groups.value.flatMap(g => g.list))

// the open report and tab live in the address, so a refresh or a shared link opens the same one
type Tab = 'report' | 'data'
const openKey = computed(() => (typeof route.query.r === 'string' ? route.query.r : ''))
const tab = computed<Tab>(() => (route.query.tab === 'data' ? 'data' : 'report'))
const current = computed(() => all.value.find(r => r.key === openKey.value) ?? null)
const paneOpen = computed({
  get: () => !!current.value,
  set: (v) => {
    if (!v) show(null)
  }
})
function show(r: Report | null, t?: Tab) {
  const query = { ...route.query }
  delete query.r
  delete query.tab
  if (r) {
    query.r = r.key
    const want = t ?? (r.md ? 'report' : 'data')
    if (want === 'data') query.tab = 'data'
  }
  router.replace({ query })
}
const tabs = computed(() => [
  ...(current.value?.md ? [{ label: 'Report', value: 'report', icon: 'i-lucide-file-text' }] : []),
  ...(current.value?.json ? [{ label: 'Data', value: 'data', icon: 'i-lucide-braces' }] : [])
])
const tabModel = computed({
  get: () => tab.value,
  set: (v: string) => current.value && show(current.value, v as Tab)
})
const file = computed(() => (tab.value === 'data' ? current.value?.json : current.value?.md) ?? current.value?.md ?? current.value?.json ?? null)

// files are read once per visit
const cache = reactive(new Map<string, { text?: string, value?: unknown, error?: string }>())
const loading = ref(false)
watch(file, async (f) => {
  if (!f || cache.has(f.url)) return
  loading.value = true
  try {
    const text = await $fetch<string>(f.url, { responseType: 'text' })
    cache.set(f.url, f.kind === 'json' ? { value: JSON.parse(text) } : { text })
  } catch (e) {
    cache.set(f.url, { error: errorText(e) })
  } finally {
    loading.value = false
  }
}, { immediate: true })
const got = computed(() => (file.value ? cache.get(file.value.url) : undefined))

function period(s: ReportSummary | null) {
  return s?.start && s.end ? `${dayTime(s.start)} to ${dayTime(s.end)}` : ''
}
function size(n: number) {
  return n < 1024 ? `${n} B` : `${(n / 1024).toFixed(n < 10240 ? 1 : 0)} KB`
}
</script>

<template>
  <div>
    <PageHeader title="Reports" subtitle="Pilot reports, newest first. Tap one to read it here.">
      <template #right>
        <UButton icon="i-lucide-refresh-cw" color="neutral" variant="ghost" square :loading="status === 'pending'" aria-label="Refresh" @click="refresh()" />
      </template>
    </PageHeader>
    <PageBody>
      <LoadError v-if="error" :message="error.message" @retry="refresh()" />
      <template v-else-if="data">
        <section v-for="g in groups" :key="g.folder">
          <SectionTitle :title="g.title" icon="i-lucide-folder" />
          <div class="divide-y divide-default overflow-hidden rounded-xl border border-default">
            <div
              v-for="r in g.list"
              :key="r.key"
              class="flex items-center gap-3 px-3 py-2.5 text-sm transition"
              :class="current?.key === r.key ? 'bg-primary/10' : 'bg-elevated/40 hover:bg-elevated'"
            >
              <button type="button" class="flex min-w-0 flex-1 items-center gap-3 text-left" @click="show(r)">
                <span
                  class="flex size-8 flex-none items-center justify-center rounded-full"
                  :class="r.summary?.ok === false ? 'bg-error/15 text-error' : r.stem === 'to-date' ? 'bg-primary/15 text-primary' : 'bg-elevated text-muted'"
                >
                  <UIcon :name="r.stem === 'to-date' ? 'i-lucide-chart-column' : 'i-lucide-calendar-days'" class="size-4" />
                </span>
                <span class="min-w-0 flex-1">
                  <span class="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                    <span class="font-semibold">{{ titleOf(r.stem) }}</span>
                    <UBadge
                      v-if="r.summary && r.summary.ok !== null"
                      :label="r.summary.ok ? 'Healthy' : `${r.summary.problems || 'Some'} problem${r.summary.problems === 1 ? '' : 's'}`"
                      :color="r.summary.ok ? 'success' : 'error'"
                      variant="subtle"
                      size="sm"
                    />
                  </span>
                  <span class="block truncate text-xs text-muted">
                    {{ period(r.summary) || dayTime(r.mtime) }}
                  </span>
                  <span v-if="r.summary?.triggered != null" class="block truncate text-xs text-dimmed">
                    {{ r.summary.triggered }} chat spikes · {{ r.summary.ready ?? 0 }} clips made · {{ r.summary.accepted ?? 0 }} rated good, {{ r.summary.rejected ?? 0 }} bad
                  </span>
                </span>
              </button>
              <div class="flex flex-none items-center gap-1">
                <UButton v-if="r.md" label="Read" icon="i-lucide-file-text" size="xs" color="neutral" variant="soft" class="hidden sm:inline-flex" @click="show(r, 'report')" />
                <UButton v-if="r.json" label="Data" icon="i-lucide-braces" size="xs" color="neutral" variant="soft" @click="show(r, 'data')" />
                <UButton v-if="r.html && !r.md && !r.json" label="Open" icon="i-lucide-external-link" size="xs" color="neutral" variant="soft" :to="r.html.url" target="_blank" external />
              </div>
            </div>
          </div>
        </section>
        <p v-if="!groups.length" class="text-sm text-muted">
          None yet.
        </p>
      </template>
    </PageBody>

    <UDrawer
      v-model:open="paneOpen"
      :direction="wide ? 'right' : 'bottom'"
      :title="current ? titleOf(current.stem) : 'Report'"
      :description="current ? (current.summary?.title || folderTitle(current.folder)) : ''"
      :ui="{ content: wide ? 'w-[52rem] max-w-[92vw]' : 'max-h-[92dvh]', body: 'min-h-0' }"
    >
      <template #body>
        <div v-if="current" class="flex min-h-0 flex-col gap-3">
          <div class="flex flex-wrap items-center gap-2">
            <UTabs v-if="tabs.length > 1" v-model="tabModel" :items="tabs" :content="false" size="sm" />
            <span class="flex-1" />
            <span v-if="file" class="text-xs text-dimmed">{{ file.name }}, {{ size(file.size) }}</span>
            <UButton v-if="file" icon="i-lucide-external-link" label="New tab" size="xs" color="neutral" variant="ghost" :to="file.url" target="_blank" external />
          </div>
          <USkeleton v-if="loading && !got" class="h-64 rounded-xl" />
          <UAlert v-else-if="got?.error" color="error" variant="subtle" icon="i-lucide-circle-alert" :title="`Could not read ${file?.name}`" :description="got.error" />
          <MarkdownLite v-else-if="got?.text !== undefined" :source="got.text" />
          <JsonView v-else-if="got && 'value' in got" :value="got.value" :open-depth="1" search />
        </div>
      </template>
    </UDrawer>
  </div>
</template>
