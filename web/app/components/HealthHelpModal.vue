<script setup lang="ts">
import { serviceHelp, type HealthIssue } from '~/utils/health'
const open = defineModel<boolean>('open', { default: false })
const props = defineProps<{ issue: HealthIssue }>()
const service = computed(() => props.issue === 'storage' ? null : serviceHelp[props.issue])
const { copy } = useShare()
const checks = computed(() => service.value ? [
  { label: 'Check the service', command: `sudo systemctl status ${service.value.unit} --no-pager` },
  { label: 'Read recent errors', command: `sudo journalctl -u ${service.value.unit} -n 50 --no-pager` }
] : [{ label: 'Check free space on each volume', command: 'df -h' }])
</script>

<template>
  <UModal v-model:open="open" :title="service ? `Resolve ${service.label.toLowerCase()}` : 'Resolve storage pressure'" description="These steps are performed on the Linux host running stream-clips.">
    <template #body>
      <div class="space-y-5">
        <div class="rounded-xl border border-warning/30 bg-warning/5 p-4 text-sm">
          <p class="font-semibold">{{ service ? 'The service has not checked in recently' : 'Your raw-video quota is nearly full' }}</p>
          <p class="mt-2 text-muted">{{ service ? `${service.purpose} It may be stopped, restarting, or busy. Check its status and recent errors before taking action.` : 'Check available disk space and your retention limits to find out whether old recordings are being removed as expected.' }}</p>
        </div>
        <ol class="space-y-4 text-sm">
          <li><span class="font-semibold">1. Open a terminal on the service host.</span><p class="mt-1 text-muted">Use your normal SSH or container-console access. Run these commands inside the machine or container where stream-clips is installed.</p></li>
          <li>
            <p class="font-semibold">2. Inspect the problem.</p>
            <div v-for="check in checks" :key="check.command" class="mt-3 rounded-lg border border-default p-3">
              <div class="mb-2 flex items-center justify-between gap-2"><span class="text-xs text-muted">{{ check.label }}</span><UButton icon="i-lucide-copy" :aria-label="`Copy: ${check.label}`" color="neutral" variant="ghost" size="xs" @click="copy(check.command)" /></div>
              <code class="block break-words text-xs">{{ check.command }}</code>
            </div>
          </li>
          <li v-if="service"><p class="font-semibold">3. Resolve the reported error, then restart if needed.</p><p class="mt-1 text-muted">Correct missing configuration, permissions, or connection errors shown in the logs. Let active renders or uploads finish before restarting a busy service.</p><code class="mt-2 block rounded-lg bg-elevated p-3 text-xs break-words">sudo systemctl restart {{ service.unit }}</code></li>
          <li v-else><p class="font-semibold">3. Review retention and capacity.</p><p class="mt-1 text-muted">Check the storage limits in Settings. Keep any media you need before changing retention. If space does not recover, inspect the retention service with <code>sudo systemctl status clips-retention --no-pager</code>.</p></li>
          <li><p class="font-semibold">4. Return and refresh health.</p><p class="mt-1 text-muted">A recovered service should report a fresh heartbeat. Today refreshes within 15 seconds; use Refresh to check sooner.</p></li>
        </ol>
        <div class="flex flex-wrap gap-2">
          <UButton v-if="!service" to="/settings#server" label="View storage settings" icon="i-lucide-settings" @click="open = false" />
          <UButton to="/status#services" label="View service activity" icon="i-lucide-activity" color="neutral" variant="outline" @click="open = false" />
        </div>
      </div>
    </template>
  </UModal>
</template>
