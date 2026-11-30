<script setup lang="ts">
import type { ServerChange, ServerField, ServerSettings, ServerValue } from '~/utils/types'
import { errorText } from '~/utils/text'
const props = defineProps<{ value: ServerSettings, configPath?: string }>()
const emit = defineEmits<{ saved: [value: ServerSettings] }>()
const api = useApi()
const draft = reactive<Record<string, string>>({})
const original = ref<Record<string, string>>({})
const resets = reactive(new Set<string>())
const draftRevision = ref('')
const errors = ref<Record<string, string>>({})
const pending = ref(false)
const reviewOpen = ref(false)
const preview = ref<{ changes: ServerChange[], risks: string[] } | null>(null)
const reviewed = ref<{ revision: string, changes: Record<string, ServerValue | null> } | null>(null)
const acknowledge = ref(false)
const fields = computed(() => props.value.groups.flatMap(g => g.fields))
const dirty = computed(() => fields.value.some(f => draft[f.key] !== original.value[f.key] || (resets.has(f.key) && f.overridden)))
const stale = computed(() => draftRevision.value !== props.value.revision)
function text(value: ServerValue) { return Array.isArray(value) ? value.join('\n') : String(value) }
function load() {
  for (const f of fields.value) draft[f.key] = text(f.value)
  original.value = { ...draft }
  draftRevision.value = props.value.revision
  resets.clear(); errors.value = {}
}
watch(() => props.value.revision, () => { if (!dirty.value) load() }, { immediate: true })
function resetField(f: ServerField) { draft[f.key] = text(f.baseline); resets.add(f.key); errors.value = {} }
function editField(f: ServerField, value: string | number | undefined) { draft[f.key] = String(value ?? ''); resets.delete(f.key); errors.value = {} }
function patch() {
  const changes: Record<string, ServerValue | null> = {}
  const invalid: Record<string, string> = {}
  for (const f of fields.value) {
    if (resets.has(f.key)) { if (f.overridden || draft[f.key] !== original.value[f.key]) changes[f.key] = null; continue }
    if (draft[f.key] === original.value[f.key]) continue
    const raw = (draft[f.key] ?? '').trim()
    if (f.kind === 'number' || f.kind === 'integer') {
      const n = Number(raw)
      if (!raw || !Number.isFinite(n)) { invalid[f.key] = 'Enter a number.'; continue }
      changes[f.key] = n
    } else if (f.kind === 'times' || f.kind === 'tags') changes[f.key] = raw ? raw.split(/[\s,]+/).filter(Boolean) : []
    else changes[f.key] = raw
  }
  errors.value = invalid
  return Object.keys(invalid).length ? null : changes
}
async function request(body: Record<string, unknown>) {
  try { return await $fetch<{ ok: boolean, message?: string, server?: ServerSettings, changes?: ServerChange[], risks?: string[] }>('/api/settings', { method: 'POST', body }) }
  catch (error) {
    const failure = error as { data?: { errors?: Record<string, string>, message?: string } }
    errors.value = failure.data?.errors ?? { _form: failure.data?.message ?? errorText(error) }
    reviewOpen.value = false
    return null
  }
}
async function review() {
  const changes = patch()
  if (!changes || !Object.keys(changes).length) return
  pending.value = true
  try {
    const payload = { revision: draftRevision.value, changes }
    const res = await request({ action: 'server_preview', ...payload })
    if (res?.ok) { reviewed.value = payload; preview.value = { changes: res.changes ?? [], risks: res.risks ?? [] }; acknowledge.value = false; reviewOpen.value = true }
  } finally { pending.value = false }
}
async function save() {
  if (!reviewed.value) return
  pending.value = true
  try {
    const res = await request({ action: 'server_save', ...reviewed.value, acknowledge: acknowledge.value })
    if (res?.ok && res.server) {
      reviewOpen.value = false; resets.clear(); original.value = { ...draft }
      emit('saved', res.server)
      api.done(res.message ?? 'Server settings saved')
    }
  } finally { pending.value = false }
}
</script>

<template>
  <div class="space-y-5">
    <div class="rounded-xl border border-info/25 bg-info/5 p-4 text-sm"><p class="font-semibold">Tune how your pipeline runs</p><p class="mt-1 text-muted">Changes apply to new work without restarting services. Active jobs may finish using their current settings. Review the effects before saving.</p><p class="mt-2 text-xs text-muted">Saved values take priority over the server file. Use file value restores an individual setting to that file's value.</p></div>
    <UAlert v-if="stale" color="warning" title="Settings changed elsewhere" description="Your edits are preserved. Reload current values before reviewing them again." />
    <UAlert v-if="errors._form" color="error" :title="errors._form" />
    <details v-for="(group, i) in value.groups" :key="group.title" :open="i === 0 || group.fields.some(f => errors[f.key])" class="group/server space-y-4 rounded-xl border border-default bg-default/40 p-4">
      <summary class="flex cursor-pointer items-center gap-3 font-semibold"><UIcon :name="group.icon" class="size-5 shrink-0 text-primary" /><span class="min-w-0 flex-1">{{ group.title }}</span><span class="text-xs font-normal text-muted">{{ group.fields.length }} settings</span><UIcon name="i-lucide-chevron-down" class="size-4 shrink-0 group-open/server:rotate-180" /></summary>
      <p class="text-xs text-muted">{{ group.description }}</p>
      <div class="grid gap-x-6 gap-y-5 lg:grid-cols-2">
        <UFormField v-for="f in group.fields" :key="f.key" :label="f.label" :hint="f.unit || undefined" :error="errors[f.key]" :description="f.help || undefined">
          <UTextarea v-if="f.kind === 'times' || f.kind === 'tags'" :model-value="draft[f.key] ?? ''" :aria-label="f.label" :rows="2" autoresize :maxrows="6" class="w-full" @update:model-value="editField(f, $event)" />
          <UInput v-else :model-value="draft[f.key] ?? ''" :type="f.kind === 'time' ? 'time' : 'number'" :min="f.min ?? undefined" :max="f.max ?? undefined" :step="f.step" :aria-label="f.label" class="w-full" @update:model-value="editField(f, $event)" />
          <div class="mt-1 flex flex-wrap items-center justify-between gap-1 text-xs"><code class="text-dimmed">{{ f.key }}</code><button type="button" :aria-label="`Use file value for ${f.label}`" class="text-primary hover:underline disabled:text-dimmed disabled:no-underline" :disabled="!f.overridden && draft[f.key] === text(f.baseline)" @click="resetField(f)">Use file value</button></div>
          <p v-if="resets.has(f.key)" class="mt-1 text-xs text-primary">Will restore the file value when saved.</p>
        </UFormField>
      </div>
    </details>
    <div v-if="dirty || stale" class="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-primary/25 bg-elevated p-4"><p class="text-sm font-medium">{{ stale ? 'Reload to review your edits against current settings.' : 'You have unsaved server settings.' }}</p><div class="flex gap-2"><UButton :label="stale ? 'Reload current values' : 'Discard edits'" color="neutral" variant="outline" :disabled="pending" @click="load" /><UButton v-if="!stale" label="Review changes" icon="i-lucide-list-checks" :loading="pending" @click="review" /></div></div>
    <details class="space-y-3 rounded-xl border border-default p-4"><summary class="cursor-pointer text-sm font-semibold">Managed on the host</summary><dl class="grid gap-3 text-sm sm:grid-cols-3"><div><dt class="text-xs text-muted">Time zone</dt><dd>{{ value.timezone }}</dd></div><div><dt class="text-xs text-muted">Recording quality, best first</dt><dd>{{ value.quality.join(', ') }}</dd></div><div><dt class="text-xs text-muted">Tighter-cut profile</dt><dd>{{ value.cut_mode }}</dd></div></dl><p class="text-xs text-muted">Credentials, network access, file paths, models, and other infrastructure settings remain in <code>{{ configPath || 'clips.toml' }}</code> and may need a service restart after editing on the host. Changing an advanced setting here does not enable publishing.</p></details>
    <UModal v-model:open="reviewOpen" title="Review server changes" description="Check each value and when it takes effect before saving." :dismissible="!pending" :close="!pending">
      <template #body><div class="space-y-4"><div v-for="change in preview?.changes ?? []" :key="change.key" class="space-y-2 rounded-xl border border-default p-3"><p class="text-sm font-semibold">{{ change.label }}<span v-if="change.reset" class="ml-2 text-xs font-normal text-primary">Restore file value</span></p><div class="grid grid-cols-[1fr_auto_1fr] items-start gap-3 text-sm"><div><p class="text-xs text-muted">Current</p><p class="whitespace-pre-line break-words">{{ text(change.before) || 'Empty' }}</p></div><UIcon name="i-lucide-arrow-right" class="mt-4 size-4 text-dimmed" /><div><p class="text-xs text-muted">After save</p><p class="whitespace-pre-line break-words font-medium">{{ text(change.after) || 'Empty' }}</p></div></div><p class="text-xs text-muted">{{ change.timing }}</p></div><UAlert v-for="risk in preview?.risks ?? []" :key="risk" color="warning" icon="i-lucide-triangle-alert" :title="risk" /><UCheckbox v-if="preview?.risks.length" v-model="acknowledge" label="I understand these effects, including any recording stops or permanent media cleanup." /></div></template>
      <template #footer><div class="flex w-full justify-end gap-2"><UButton label="Back to editing" color="neutral" variant="outline" :disabled="pending" @click="reviewOpen = false" /><UButton label="Save server settings" :loading="pending" :disabled="!!preview?.risks.length && !acknowledge" @click="save" /></div></template>
    </UModal>
  </div>
</template>
