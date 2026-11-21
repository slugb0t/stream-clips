<script setup lang="ts">
import type { EvalDetail } from '~/utils/types'
import { ago, errorText } from '~/utils/text'

definePageMeta({ detail: true })

const route = useRoute()
const router = useRouter()
const api = useApi()
const id = computed(() => String(route.params.id))
const win = ref<EvalDetail | null>(null)
const loadError = ref('')
const note = ref('')
const busy = ref<string | null>(null)

async function load() {
  loadError.value = ''
  try {
    win.value = await $fetch<EvalDetail>(`/api/eval/${encodeURIComponent(id.value)}`)
    note.value = ''
  } catch (e) {
    loadError.value = errorText(e)
  }
}
watch(id, () => {
  win.value = null
  load()
}, { immediate: true })

async function rate(verdict: string) {
  if (!win.value || busy.value) return
  busy.value = verdict
  const res = await api.post<{ ok: boolean, message: string }>(`/api/eval/${encodeURIComponent(id.value)}/review`, { verdict, note: note.value, opened_at: win.value.opened_at })
  busy.value = null
  if (!res?.ok) return
  api.done(res.message)
  if (win.value.next) router.replace(`/e/${encodeURIComponent(win.value.next)}`)
  else router.replace('/eval')
}
</script>

<template>
  <div class="pb-[calc(5rem+env(safe-area-inset-bottom))]">
    <PageHeader :title="win?.login || 'Miss check'" :subtitle="win?.time" back="/eval" />
    <PageBody>
      <LoadError v-if="loadError" :message="loadError" @retry="load()" />
      <template v-if="win">
        <ClipVideo v-if="win.video" :src="win.video" />
        <UAlert v-else color="warning" variant="subtle" description="The video of this window is gone." />
        <UAlert
          v-if="win.last"
          color="neutral"
          variant="subtle"
          icon="i-lucide-history"
          :description="`Rated ${win.last.verdict} ${ago(win.last.t)}${win.last.note ? ': ' + win.last.note : ''}`"
        />
        <UTextarea v-model="note" autoresize :rows="2" placeholder="What was missed? (optional)" class="w-full" />
        <p class="text-xs text-muted">
          {{ win.rule }}
        </p>
      </template>
    </PageBody>
    <ActionBar v-if="win">
      <UButton label="Missed highlight" color="error" variant="soft" size="lg" :loading="busy === 'missed'" @click="rate('missed')" />
      <UButton label="Unsure" color="neutral" variant="outline" size="lg" :loading="busy === 'unsure'" @click="rate('unsure')" />
      <UButton label="Nothing" color="success" size="lg" :loading="busy === 'nothing'" @click="rate('nothing')" />
    </ActionBar>
  </div>
</template>
