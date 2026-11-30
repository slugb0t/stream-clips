<script setup lang="ts">
import guides from '../../../assets/platform-guides.json'
import type { SettingsData } from '~/utils/types'
const props = defineProps<{ connections: SettingsData['connections'], configPath?: string }>()
const selectedKey = ref('')
const open = ref(false)
const selected = computed(() => guides.platforms.find(p => p.key === selectedKey.value))
const { copy } = useShare()
function connection(key: string) { return props.connections.find(c => c.key === key) }
function show(key: string) { selectedKey.value = key; open.value = true }
</script>

<template>
  <section aria-labelledby="publishing-accounts-title" class="space-y-3">
    <div><h3 id="publishing-accounts-title" class="font-display font-bold">Publishing accounts</h3><p class="mt-1 text-sm text-muted">Setup, limitations, and ways to share on each platform.</p></div>
    <div class="grid gap-3 lg:grid-cols-2">
      <article v-for="platform in guides.platforms" :id="`connection-${platform.key}`" :key="platform.key" class="flex scroll-mt-36 flex-col gap-3 rounded-xl border border-default bg-default/40 p-4">
        <div class="flex items-center gap-3"><span class="grid size-10 shrink-0 place-items-center rounded-xl bg-primary/10 text-primary"><UIcon :name="platform.icon" class="size-5" /></span><div class="min-w-0 flex-1"><h4 class="font-semibold">{{ platform.name }}</h4><p class="text-xs text-muted">{{ platform.mode === 'native' ? 'Publishing integration' : 'Manual handoff' }}</p></div><UBadge :label="platform.mode === 'native' ? (connection(platform.key)?.configured ? 'Configured' : 'Setup needed') : 'Manual'" :color="platform.mode === 'native' && connection(platform.key)?.configured ? 'success' : 'neutral'" variant="subtle" size="sm" /></div>
        <p class="text-sm text-muted">{{ platform.summary }}</p>
        <div class="mt-auto flex flex-wrap items-center justify-between gap-2"><span class="text-xs text-dimmed">{{ platform.mode === 'native' ? (connection(platform.key)?.enabled ? 'Platform publishing enabled' : 'Platform publishing off') : 'No account connection in this app' }}</span><UButton label="Setup & limitations" :aria-label="`${platform.name}: setup and limitations`" icon="i-lucide-book-open" color="neutral" variant="outline" size="sm" @click="show(platform.key)" /></div>
      </article>
    </div>
    <UModal v-model:open="open" :title="selected ? `${selected.name} setup` : 'Platform setup'" :description="selected?.summary" :ui="{ content: 'sm:max-w-2xl' }">
      <template #body>
        <div v-if="selected" class="space-y-6">
          <UAlert variant="subtle" :color="selected.mode === 'native' ? 'info' : 'neutral'" :icon="selected.mode === 'native' ? 'i-lucide-plug' : 'i-lucide-share-2'" :title="selected.mode === 'native' ? 'Host setup is required for this integration' : 'Manual publishing in this version'" :description="selected.mode === 'native' ? 'Authorize on the service host first. A saved connection does not verify access or enable publishing.' : 'This app prepares the video and post text. Complete the upload on the platform; there is no Connect button or automatic publisher for it here.'" />
          <section class="space-y-2"><h3 class="text-sm font-semibold">What you need</h3><ul class="list-disc space-y-2 pl-5 text-sm text-muted"><li v-for="requirement in selected.requirements" :key="requirement">{{ requirement }}</li></ul></section>
          <section class="space-y-3"><h3 class="text-sm font-semibold">{{ selected.mode === 'native' ? 'Connect and verify' : 'Share a clip' }}</h3><ol class="space-y-4"><li v-for="(step, i) in selected.steps" :key="step.title" class="flex gap-3"><span class="grid size-7 shrink-0 place-items-center rounded-full bg-primary/10 text-xs font-bold text-primary">{{ i + 1 }}</span><div class="min-w-0"><p class="text-sm font-semibold">{{ step.title }}</p><p class="mt-1 text-sm text-muted">{{ step.text }}</p></div></li></ol></section>
          <details v-if="selected.mode === 'native'" class="space-y-4 rounded-xl border border-default p-4"><summary class="cursor-pointer text-sm font-semibold">Service host commands and publishing flags</summary><p class="text-xs text-muted">Run these in a terminal on the Linux service host. Keep app secrets and tokens in the hidden login prompts.</p><div v-for="command in selected.commands" :key="command" class="flex items-center gap-2 rounded-lg bg-elevated p-3"><code class="min-w-0 flex-1 break-words text-xs">{{ command }}</code><UButton icon="i-lucide-copy" :aria-label="`Copy ${command}`" square size="xs" color="neutral" variant="ghost" @click="copy(command)" /></div><p class="text-xs text-muted">Publishing flags belong in <code>{{ configPath || 'clips.toml' }}</code> on the host. They are separate from the Advanced editor. Restart clips-posts and clips-web after changing these host-only flags, letting active uploads or drafts finish first.</p><pre class="overflow-x-auto rounded-lg bg-elevated p-3 text-xs"><code>{{ selected.config }}</code></pre><p class="text-xs text-muted">Start with automatic publishing off. After a manual publish works, host modes are <code>approved</code> or <code>all</code> (includes auto-picked clips). Posting while away can override those automatic modes while active.</p><details class="space-y-2"><summary class="cursor-pointer text-xs font-medium">Permissions checked by this build</summary><p class="break-words text-xs text-muted">{{ guides.permissions.join(', ') }}</p><p class="text-xs text-muted">Grant the permissions available for your app's Facebook Login route, plus any dependencies Meta requires. Follow the app dashboard if business-asset access needs additional permissions.</p></details></details>
          <section class="space-y-2"><h3 class="text-sm font-semibold">Limitations</h3><ul class="list-disc space-y-2 pl-5 text-sm text-muted"><li v-for="limit in selected.limits" :key="limit">{{ limit }}</li></ul></section>
          <section class="space-y-2 rounded-xl border border-primary/20 bg-primary/5 p-4"><h3 class="text-sm font-semibold">Available workaround</h3><p class="text-sm text-muted">{{ selected.workaround }}</p><UButton to="/queue" label="Open Queue" icon="i-lucide-share-2" size="sm" @click="open = false" /></section>
          <p class="text-xs text-muted">{{ selected.metrics }}</p>
          <p class="text-xs text-muted">Finish sharing or download a copy for every intended platform before marking a clip Done. Done can delete its video files.</p>
          <section class="space-y-2 border-t border-default pt-4"><h3 class="text-xs font-semibold text-muted">Official guidance</h3><div class="flex flex-wrap gap-2"><a v-for="link in selected.links" :key="link.url" :href="link.url" target="_blank" rel="noopener noreferrer" class="inline-flex items-center gap-1 text-xs text-primary underline-offset-4 hover:underline">{{ link.label }}<UIcon name="i-lucide-external-link" class="size-3 shrink-0" /></a></div><p class="text-xs text-dimmed">Requirements checked {{ guides.checked }}. Platform rules can change.</p></section>
        </div>
      </template>
      <template #footer><div class="flex w-full flex-wrap justify-end gap-2"><UButton v-if="selected?.mode === 'native'" to="/settings#automation" label="Automation controls" color="neutral" variant="outline" @click="open = false" /><UButton label="Close guide" color="neutral" variant="soft" @click="open = false" /></div></template>
    </UModal>
  </section>
</template>
