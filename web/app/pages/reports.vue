<script setup lang="ts">
import type { ReportFile } from '~/utils/types'
import { dayTime } from '~/utils/text'

const { data, error, refresh, status } = await useFetch<{ items: ReportFile[] }>('/api/reports')
const groups = computed(() => {
  const out = new Map<string, ReportFile[]>()
  for (const f of data.value?.items ?? []) {
    const key = f.folder || 'Reports'
    out.set(key, [...(out.get(key) ?? []), f])
  }
  return [...out.entries()]
})
const ICON: Record<string, string> = { md: 'i-lucide-file-text', json: 'i-lucide-file-json', html: 'i-lucide-file-code' }
</script>

<template>
  <div>
    <PageHeader title="Reports" subtitle="Pilot reports, newest first">
      <template #right>
        <UButton icon="i-lucide-refresh-cw" color="neutral" variant="ghost" square :loading="status === 'pending'" aria-label="Refresh" @click="refresh()" />
      </template>
    </PageHeader>
    <PageBody>
      <LoadError v-if="error" :message="error.message" @retry="refresh()" />
      <template v-else-if="data">
        <section v-for="[folder, files] in groups" :key="folder">
          <SectionTitle :title="folder" icon="i-lucide-folder" />
          <div class="divide-y divide-default overflow-hidden rounded-xl border border-default">
            <a
              v-for="f in files"
              :key="f.path"
              :href="f.url"
              target="_blank"
              rel="noopener"
              class="flex items-center gap-3 bg-elevated/40 px-3 py-2.5 text-sm transition hover:bg-elevated"
            >
              <UIcon :name="ICON[f.kind] || 'i-lucide-file'" class="size-4 flex-none text-muted" />
              <span class="min-w-0 flex-1 truncate">{{ f.name }}</span>
              <span class="flex-none text-xs text-dimmed">{{ dayTime(f.mtime) }}</span>
            </a>
          </div>
        </section>
        <p v-if="!groups.length" class="text-sm text-muted">
          None yet.
        </p>
      </template>
    </PageBody>
  </div>
</template>
