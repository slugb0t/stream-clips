<script setup lang="ts">
import type { Disk, Setup, Today } from '~/utils/types'
import type { HealthIssue } from '~/utils/health'
const props = defineProps<{ health: Today['health'], setup: Setup, disk: Disk }>()
const helpOpen = ref(false)
const issue = ref<HealthIssue>('monitor')
function resolve(value: HealthIssue) { issue.value = value; helpOpen.value = true }
const definitions = [
  { key: 'monitor', label: 'Stream monitoring', ready: 'Watching for eligible live streams.', fix: 'No recent check-in. Open the recovery steps.' },
  { key: 'chat', label: 'Chat signals', ready: 'Ready to listen for chat reactions.', fix: 'No recent check-in. Open the recovery steps.' },
  { key: 'worker', label: 'Clip processing', ready: 'Ready to create and render clips.', fix: 'No recent check-in. Open the recovery steps.' },
  { key: 'posts', label: 'Post preparation', ready: 'Ready to draft captions and prepare posts.', fix: 'No recent check-in. Open the recovery steps.' }
] as const
const ready = computed(() => definitions.filter(row => props.health.services[row.key]).length)
const diskPct = computed(() => 100 * props.disk.raw_gb / Math.max(1, props.disk.raw_quota_gb))
</script>

<template>
  <section>
    <SectionTitle title="System health" icon="i-lucide-heart-pulse">
      <span class="hidden text-xs text-muted sm:inline">{{ ready }} of {{ definitions.length }} services ready</span>
      <UButton to="/status" label="Details" trailing-icon="i-lucide-arrow-right" color="neutral" variant="ghost" size="xs" />
    </SectionTitle>
    <div class="divide-y divide-default rounded-xl border border-default bg-elevated/40 px-4">
      <div class="flex items-center gap-3 py-3">
        <UIcon :name="health.twitch_auth ? 'i-lucide-circle-check' : 'i-lucide-plug'" class="size-5 shrink-0" :class="health.twitch_auth ? 'text-success' : 'text-warning'" />
        <div class="min-w-0 flex-1"><p class="text-sm font-medium">Twitch connection</p><p class="text-xs text-muted">{{ health.twitch_auth ? 'Connected and ready to check streams.' : 'Connect your Twitch app and authorize the login.' }}</p></div>
        <UBadge v-if="health.twitch_auth" label="Ready" color="success" variant="subtle" size="sm" />
        <UButton v-else to="/settings#connections" label="Connect" size="xs" color="warning" variant="soft" />
      </div>
      <div v-if="!setup.streamers" class="flex items-center gap-3 py-3">
        <UIcon name="i-lucide-radio-tower" class="size-5 shrink-0 text-muted" />
        <div class="min-w-0 flex-1"><p class="text-sm font-medium">Watched streamers</p><p class="text-xs text-muted">{{ health.twitch_auth ? 'Choose who to record and their categories.' : 'Connect Twitch first, then choose your streamers.' }}</p></div>
        <UButton :to="health.twitch_auth ? '/streamers?add=1' : '/settings#connections'" :label="health.twitch_auth ? 'Add' : 'Set up'" size="xs" color="neutral" variant="soft" />
      </div>
      <div v-for="row in definitions" :key="row.key" class="flex items-center gap-3 py-3">
        <UIcon :name="health.services[row.key] ? 'i-lucide-circle-check' : 'i-lucide-circle-alert'" class="size-5 shrink-0" :class="health.services[row.key] ? 'text-success' : 'text-error'" />
        <div class="min-w-0 flex-1"><p class="text-sm font-medium">{{ row.label }}</p><p class="text-xs text-muted">{{ health.services[row.key] ? row.ready : row.fix }}</p></div>
        <UBadge v-if="health.services[row.key]" label="Ready" color="success" variant="subtle" size="sm" />
        <UButton v-else label="Resolve" :aria-label="`Resolve ${row.label.toLowerCase()}`" icon="i-lucide-circle-help" color="error" variant="soft" size="xs" @click="resolve(row.key)" />
      </div>
      <div class="space-y-2 py-3">
        <div class="flex flex-wrap justify-between gap-1 text-xs text-muted"><span>Raw video storage</span><span>{{ disk.raw_gb.toFixed(0) }} of {{ disk.raw_quota_gb }} GB</span></div>
        <UProgress :model-value="Math.min(100, diskPct)" size="sm" :color="diskPct > 90 ? 'warning' : 'primary'" />
        <UButton v-if="diskPct > 90" label="Storage nearly full: resolve" color="warning" variant="link" :padded="false" size="xs" @click="resolve('storage')" />
      </div>
    </div>
    <HealthHelpModal v-model:open="helpOpen" :issue="issue" />
  </section>
</template>
