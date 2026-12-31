<script setup lang="ts">
import type { Automation, Autopost, PostingGoal, SettingsData, ServerSettings, StyleNote } from '~/utils/types'
import { ago } from '~/utils/text'

// Settings in one place: what can be changed here (posting while away, caption style notes),
// where the rest is changed, and what clips.toml on the server sets.
const route = useRoute()
const serverOpen = ref(route.hash === '#server')
watch(() => route.hash, hash => { if (hash === '#server') serverOpen.value = true })
const api = useApi()
const confirm = useConfirm()
const { data, error, refresh, status } = await useFetch<SettingsData>('/api/settings')

function onAutopost(v: Autopost) {
  if (data.value) data.value = { ...data.value, autopost: v }
}
function onAutomation(v: Automation) {
  if (data.value) data.value = { ...data.value, automation: v }
}
function onGoal(v: PostingGoal) {
  if (data.value) data.value = { ...data.value, goal: v }
}

async function onServer(value: ServerSettings) {
  if (data.value) data.value = { ...data.value, server: value }
  await refresh()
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
    <PageHeader title="Settings" subtitle="Automation, daily goal, publishing, and caption style">
      <template #right>
        <UButton icon="i-lucide-refresh-cw" color="neutral" variant="ghost" square :loading="status === 'pending'" aria-label="Refresh" @click="refresh()" />
      </template>
    </PageHeader>
    <PageBody>
      <LoadError v-if="error" :message="error.message" @retry="refresh()" />
      <template v-else-if="data">
        <nav aria-label="Settings sections" class="sticky top-[calc(3.5rem+env(safe-area-inset-top))] z-20 -mx-4 flex gap-2 overflow-x-auto border-y border-default bg-default/95 px-4 py-3 backdrop-blur sm:-mx-6 sm:px-6 [&>a]:shrink-0">
          <UButton to="#connections" label="Connections" icon="i-lucide-plug" color="neutral" variant="soft" size="sm" />
          <UButton to="#automation" label="Automation" icon="i-lucide-workflow" color="neutral" variant="soft" size="sm" />
          <UButton to="#daily-goal" label="Posting" icon="i-lucide-calendar" color="neutral" variant="soft" size="sm" />
          <UButton to="#model" label="Model" icon="i-lucide-brain" color="neutral" variant="soft" size="sm" />
          <UButton to="#caption-style" label="Caption style" icon="i-lucide-pen-line" color="neutral" variant="soft" size="sm" />
          <UButton to="#server" label="Server" icon="i-lucide-server" color="neutral" variant="soft" size="sm" />
        </nav>
        <div class="space-y-10">
        <SettingsSection id="connections" title="Connections and setup" icon="i-lucide-plug" description="Connect your accounts and choose the streamers to watch.">
          <GetStarted v-if="!data.setup.done" :setup="data.setup" @refresh="refresh()" />
          <div class="rounded-xl border border-default bg-elevated/40 p-4">
            <div class="flex flex-wrap items-center gap-2">
              <UBadge :label="data.setup.login ? 'Twitch connected' : 'Twitch not connected'" :color="data.setup.login ? 'success' : 'neutral'" variant="subtle" />
            </div>
            <div class="mt-3 divide-y divide-default">
              <div v-for="connection in data.connections.filter(c => !['instagram', 'facebook'].includes(c.key))" :key="connection.key" class="flex flex-wrap items-center gap-2 py-2 text-sm">
                <span class="min-w-20 flex-1 font-medium">{{ connection.label }}</span>
                <UBadge :label="connection.configured ? 'Configured' : 'Not configured'" :color="connection.configured ? 'success' : 'neutral'" variant="subtle" size="sm" />
                <span class="text-xs text-muted">{{ connection.use }} {{ connection.enabled ? 'enabled' : 'off' }}</span>
              </div>
            </div>
            <p class="mt-3 text-xs text-muted">Twitch is required for recording. Publishing connections below are optional; each guide explains setup and available alternatives.</p>
            <UButton to="/streamers" :label="`Manage streamers (${data.setup.streamers})`" icon="i-lucide-radio-tower" color="neutral" variant="link" :padded="false" class="mt-2" />
          </div>
          <PlatformConnectionGuides :connections="data.connections" :config-path="data.config_path" />
        </SettingsSection>
        <SettingsSection id="automation" title="Automation" icon="i-lucide-workflow" description="Pause the whole system or manage individual stages.">
          <AutomationCard :value="data.automation" detailed embedded @saved="onAutomation" />
        </SettingsSection>
        <SettingsSection id="daily-goal" title="Posting and schedule" icon="i-lucide-calendar" description="Set your daily target and decide when publishing can run.">
          <PostingGoalCard :value="data.goal" :automatic-on="data.autopost.on" @saved="onGoal" />
          <AutopostCard :value="data.autopost" @saved="onAutopost" />
        </SettingsSection>

        <SettingsSection id="model" title="Model" icon="i-lucide-brain" description="What writes the captions and looks at the clips.">
          <ModelsCard />
        </SettingsSection>

        <!-- caption style -->
        <SettingsSection id="caption-style" title="Caption style" icon="i-lucide-pen-line">
          <template #trailing><span class="shrink-0 text-xs text-muted">{{ data.style.items.filter(i => i.in_use).length }} in use</span></template>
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
        </SettingsSection>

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
        <details id="server" :open="serverOpen" class="scroll-mt-36 space-y-5 rounded-2xl border border-default bg-elevated/20 p-4 sm:p-6" @toggle="serverOpen = ($event.target as HTMLDetailsElement).open">
          <summary class="flex cursor-pointer items-center gap-4 font-display text-lg font-extrabold"><span class="grid size-12 shrink-0 place-items-center rounded-2xl border border-primary/20 bg-primary/10 text-primary"><UIcon name="i-lucide-server" class="size-7" /></span>Advanced server configuration<UIcon name="i-lucide-chevron-down" class="ml-auto size-5 shrink-0" /></summary>
          <UButton to="/reports" label="Historical reports" icon="i-lucide-file-chart-column" color="neutral" variant="outline" size="sm" />
          <ServerConfigEditor v-if="data.server" :value="data.server" :config-path="data.config_path" @saved="onServer" />
          <template v-else>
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
          </template>
        </details>
        </div>
      </template>
      <div v-else class="space-y-3">
        <USkeleton v-for="i in 3" :key="i" class="h-40 rounded-xl" />
      </div>
    </PageBody>
  </div>
</template>
