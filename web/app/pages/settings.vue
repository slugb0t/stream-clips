<script setup lang="ts">
import type { Autopost, SettingsData, StyleNote } from '~/utils/types'
import { ago } from '~/utils/text'

// Settings in one place: what can be changed here (posting while away, caption style notes),
// where the rest is changed, and what clips.toml on the server sets.
const api = useApi()
const confirm = useConfirm()
const { data, error, refresh, status } = await useFetch<SettingsData>('/api/settings')

function onAutopost(v: Autopost) {
  if (data.value) data.value.autopost = v
}

// caption style notes
const note = ref('')
const adding = ref(false)
const STYLE_MAX = 300
async function addNote() {
  adding.value = true
  const res = await api.post<{ ok: boolean, message: string, style: SettingsData['style'] }>('/api/settings', { action: 'style_add', text: note.value })
  adding.value = false
  if (res?.ok && data.value) {
    api.done(res.message)
    data.value.style = res.style
    note.value = ''
  }
}
async function retire(n: StyleNote) {
  const ok = await confirm({ title: 'Stop using this note?', description: `"${n.text}" no longer goes to the caption model. It stays in the feedback history.`, confirmLabel: 'Stop using', color: 'error' })
  if (!ok) return
  const res = await api.post<{ ok: boolean, message: string, style: SettingsData['style'] }>('/api/settings', { action: 'style_off', id: n.id })
  if (res?.ok && data.value) {
    api.done(res.message)
    data.value.style = res.style
  }
}

const ELSEWHERE = [
  { to: '/streamers', icon: 'i-lucide-radio-tower', label: 'Streamers', text: 'who is watched, Auto, Priority or Off, and the categories each one is recorded in' },
  { to: '/scout', icon: 'i-lucide-telescope', label: 'Find streamers', text: 'the categories suggestions come from' },
  { to: '/posts', icon: 'i-lucide-clapperboard', label: 'Each clip', text: 'its caption, hashtags and a note for new options, on its page' }
]
</script>

<template>
  <div>
    <PageHeader title="Settings" subtitle="Posting, caption style, and what the server is set to">
      <template #right>
        <UButton icon="i-lucide-refresh-cw" color="neutral" variant="ghost" square :loading="status === 'pending'" aria-label="Refresh" @click="refresh()" />
      </template>
    </PageHeader>
    <PageBody>
      <LoadError v-if="error" :message="error.message" @retry="refresh()" />
      <template v-else-if="data">
        <AutopostCard :value="data.autopost" @saved="onAutopost" />

        <!-- caption style -->
        <section class="space-y-3 rounded-xl border border-default bg-elevated/40 p-4">
          <div class="flex items-center gap-2">
            <UIcon name="i-lucide-pen-line" class="size-4 text-muted" />
            <h2 class="flex-1 text-sm font-semibold">
              Caption style
            </h2>
            <span class="text-xs text-muted">{{ data.style.items.filter(i => i.in_use).length }} in use</span>
          </div>
          <p class="text-sm text-muted">
            Notes the caption model follows for every clip, newest first. It gets the newest {{ data.style.used }}.
            On a clip's page, "Apply to all future captions" adds one too.
          </p>
          <ul v-if="data.style.items.length" class="divide-y divide-default overflow-hidden rounded-lg border border-default">
            <li v-for="n in data.style.items" :key="n.id" class="flex items-start gap-3 px-3 py-2 text-sm" :class="n.in_use ? '' : 'opacity-60'">
              <div class="min-w-0 flex-1">
                <p class="break-words">
                  {{ n.text }}
                </p>
                <p class="text-xs text-dimmed">
                  {{ ago(n.t) }}<template v-if="n.clip">
                    , on a <NuxtLink :to="`/p/${encodeURIComponent(n.clip)}`" class="text-primary">clip</NuxtLink>
                  </template><template v-if="!n.in_use">
                    , too old to be sent
                  </template>
                </p>
              </div>
              <UButton icon="i-lucide-trash-2" color="neutral" variant="ghost" size="xs" square aria-label="Stop using this note" @click="retire(n)" />
            </li>
          </ul>
          <p v-else class="rounded-lg border border-dashed border-default p-3 text-sm text-muted">
            No style notes yet.
          </p>
          <div class="flex gap-2">
            <UInput v-model="note" :maxlength="STYLE_MAX" placeholder="e.g. no emojis, never say &quot;bro&quot;" class="min-w-0 flex-1" @keydown.enter="note.trim() && addNote()" />
            <UButton label="Add" icon="i-lucide-plus" :loading="adding" :disabled="!note.trim()" @click="addNote" />
          </div>
        </section>

        <!-- set on other pages -->
        <section class="space-y-2">
          <SectionTitle title="Set on other pages" icon="i-lucide-signpost" />
          <div class="grid gap-2 sm:grid-cols-3">
            <NuxtLink
              v-for="e in ELSEWHERE"
              :key="e.to"
              :to="e.to"
              class="flex gap-3 rounded-xl border border-default p-3 text-sm hover:bg-elevated"
            >
              <UIcon :name="e.icon" class="mt-0.5 size-4 shrink-0 text-muted" />
              <span><b>{{ e.label }}</b>: <span class="text-muted">{{ e.text }}</span></span>
            </NuxtLink>
          </div>
        </section>

        <!-- clips.toml -->
        <section class="space-y-3">
          <SectionTitle title="Set on the server" icon="i-lucide-server">
            <span class="text-xs text-muted">read-only</span>
          </SectionTitle>
          <p class="text-sm text-muted">
            These come from <code class="text-xs">{{ data.config_path || 'clips.toml' }}</code> in the clips container. A change there
            takes effect after a restart of the services.
          </p>
          <div class="grid gap-3 lg:grid-cols-2">
            <div v-for="g in data.config" :key="g.title" class="rounded-xl border border-default p-3">
              <p class="mb-2 flex items-center gap-2 text-sm font-semibold">
                <UIcon :name="g.icon" class="size-4 text-muted" />
                {{ g.title }}
              </p>
              <dl class="space-y-2 text-sm">
                <div v-for="r in g.rows" :key="r.label">
                  <dt class="flex flex-wrap items-baseline justify-between gap-x-2 text-xs text-muted">
                    {{ r.label }}
                    <code class="text-[10px] text-dimmed">{{ r.key }}</code>
                  </dt>
                  <dd class="break-words">
                    {{ r.value }}
                  </dd>
                </div>
              </dl>
            </div>
          </div>
        </section>
      </template>
      <div v-else class="space-y-3">
        <USkeleton v-for="i in 3" :key="i" class="h-40 rounded-xl" />
      </div>
    </PageBody>
  </div>
</template>
