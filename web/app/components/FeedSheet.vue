<script setup lang="ts">
import type { PostDetail, PostItem } from '~/utils/types'
import type { FeedForm } from '~/utils/feed'
import { ago, compact, composeText, withDownload } from '~/utils/text'

// The feed's sheet for one clip, like the comments sheet of a video app: caption choice and
// editing, chat, why it was clipped and the transcript. Approve and Reject stay on the feed's
// right side (they send what is typed here); this sheet only saves.
const props = defineProps<{ item: PostItem | null, detail: PostDetail | null, form: FeedForm | undefined, busy: string | null, wide: boolean }>()
const emit = defineEmits<{ act: [action: string, withFields: boolean], refresh: [] }>()
const open = defineModel<boolean>('open', { default: false })
const tab = defineModel<string>('tab', { default: 'caption' })
const { copy } = useShare()

const p = computed(() => props.detail)
const drafting = computed(() => p.value?.status === 'drafting' || p.value?.status === 'regen')
const can = (a: string) => !!p.value?.actions.includes(a)
const busyOn = (a: string) => props.busy === `${props.item?.id}:${a}`

const tabs = computed(() => [
  { label: 'Caption', value: 'caption', icon: 'i-lucide-captions' },
  { label: p.value?.chat.length ? `Chat ${p.value.chat.length}` : 'Chat', value: 'chat', icon: 'i-lucide-message-circle' },
  { label: 'Details', value: 'details', icon: 'i-lucide-info' },
  { label: 'Words', value: 'words', icon: 'i-lucide-scroll-text' }
])

// Options are keyed by position, as on the clip page: caption text with quotes breaks element ids.
const picked = computed({
  get: () => {
    const i = (p.value?.options ?? []).indexOf(props.form?.caption ?? '')
    return i >= 0 ? `opt-${i}` : undefined
  },
  set: (v: string | undefined) => {
    const text = v === undefined ? undefined : p.value?.options?.[Number(v.slice(4))]
    if (text !== undefined && props.form) {
      props.form.caption = text
      props.form.draft = text
    }
  }
})
const optionItems = computed(() => (p.value?.options ?? []).map((o, i) => ({ label: o, value: `opt-${i}` })))
const maxChars = computed(() => p.value?.limits.max_caption_chars ?? 150)
const preview = computed(() => (props.form ? composeText(props.form.caption, props.form.hashtags.join(' '), p.value?.credit ?? '') : ''))
const whyRows = computed(() => Object.entries(p.value?.why ?? {}))
const resultRows = computed(() => {
  const r = p.value?.results
  if (!r) return []
  return r.platforms.filter(x => r.latest[x.key]).map(x => ({ ...x, s: r.latest[x.key]! }))
})
const statusColor = computed(() => {
  const s = p.value?.status
  return s === 'approved' || s === 'auto_picked' ? 'success' : s === 'posted' ? 'primary' : s === 'rejected' ? 'error' : 'neutral'
})
function postingLine(state: string | null, at: number | null, auto: boolean) {
  if (state === 'done') return `posted${auto ? ' automatically' : ''} ${ago(at)}`
  if (state === 'queued' || state === 'publishing') return state
  if (state === 'failed') return 'last try failed'
  return 'not yet'
}
</script>

<template>
  <UDrawer
    v-model:open="open"
    :direction="wide ? 'right' : 'bottom'"
    :title="item ? item.login : 'Clip'"
    :description="item ? `${ago(item.media_onset)} · ${Math.round(item.duration_s)} s${item.signal ? ` · ${item.signal}` : ''}` : ''"
    :ui="{ content: wide ? 'w-[30rem] max-w-[92vw]' : 'h-[72dvh]', body: 'flex min-h-0 flex-1 flex-col overflow-hidden' }"
  >
    <template #body>
      <UTabs v-model="tab" :items="tabs" :content="false" size="sm" variant="link" class="mb-3 shrink-0" />
      <div class="min-h-0 flex-1 space-y-4 overflow-y-auto overscroll-contain pb-[calc(1rem+env(safe-area-inset-bottom))] text-sm">
        <div v-if="!p" class="space-y-3">
          <USkeleton v-for="i in 3" :key="i" class="h-12 rounded-lg" />
        </div>

        <!-- caption: pick, edit, rate, save -->
        <template v-else-if="tab === 'caption'">
          <div v-if="!p.status" class="rounded-xl border border-dashed border-default p-4 text-muted">
            No caption draft yet. <span class="font-medium text-default">Draft</span> on the right makes one now.
          </div>
          <div v-else-if="drafting" class="flex items-center gap-3 rounded-xl border border-default bg-elevated/40 p-4">
            <UIcon name="i-lucide-loader-circle" class="size-5 animate-spin text-primary" />
            <span class="flex-1">The caption model is drafting this one.</span>
            <UButton label="Refresh" color="neutral" variant="soft" size="sm" @click="emit('refresh')" />
          </div>
          <template v-else-if="form">
            <URadioGroup
              v-if="optionItems.length"
              v-model="picked"
              :items="optionItems"
              variant="card"
              :ui="{ fieldset: 'gap-2', item: 'p-3', label: 'font-normal' }"
            />
            <UFormField label="Caption" :hint="`${form.caption.length}/${maxChars}`" :ui="{ hint: form.caption.length > maxChars ? 'text-error' : 'text-muted' }">
              <UTextarea v-model="form.caption" autoresize :rows="2" :maxrows="6" class="w-full" />
            </UFormField>
            <UFormField label="Hashtags" :hint="`at most ${p.limits.max_tags}`">
              <UInputTags v-model="form.hashtags" placeholder="#hashtag" :max-length="40" class="w-full" />
            </UFormField>
            <div class="relative rounded-lg border border-default bg-elevated/50 p-3 pr-12 whitespace-pre-wrap">
              {{ preview }}
              <UButton icon="i-lucide-copy" color="neutral" variant="ghost" size="sm" square class="absolute right-1.5 top-1.5" aria-label="Copy text" @click="copy(preview)" />
            </div>
          </template>
          <section v-if="form && !drafting" class="space-y-3">
            <p class="text-xs text-muted">
              What is good or bad about it? Optional; sent with Approve or Reject, or with Save.
            </p>
            <TagChips v-model="form.ticked" :good="p.tags.good" :bad="p.tags.bad" />
            <UInput v-model="form.rateNote" placeholder="Why, in your words (optional)" class="w-full" />
          </section>
          <details v-if="form && p.status && !drafting" class="rounded-lg border border-default p-3">
            <summary class="cursor-pointer font-medium">
              Feedback or new options
            </summary>
            <div class="mt-3 space-y-3">
              <UTextarea v-model="form.note" autoresize :rows="2" placeholder="e.g. funnier, mention the car, never use &quot;bro&quot;" class="w-full" />
              <UCheckbox v-model="form.styleAll" label="Apply to all future captions" />
              <UButton label="New options with this note" icon="i-lucide-refresh-cw" size="sm" :loading="busyOn('regen')" @click="emit('act', 'regen', true)" />
            </div>
          </details>
          <UButton
            v-if="form && can('save')"
            label="Save caption and feedback"
            icon="i-lucide-save"
            color="neutral"
            variant="outline"
            block
            :loading="busyOn('save')"
            @click="emit('act', 'save', true)"
          />
        </template>

        <template v-else-if="tab === 'chat'">
          <p class="text-xs text-muted">
            Chat around the spike that made this clip.
          </p>
          <ChatLog :lines="p.chat" />
        </template>

        <template v-else-if="tab === 'details'">
          <div class="flex flex-wrap items-center gap-2">
            <UBadge :label="p.status_label || 'no draft'" :color="statusColor" variant="subtle" />
            <UBadge v-if="p.safety && p.safety.verdict !== 'clear'" :label="p.safety.label" :title="p.safety.what" color="error" variant="subtle" icon="i-lucide-shield-alert" />
            <UBadge v-if="p.held" label="held back" color="neutral" variant="outline" icon="i-lucide-archive" />
            <span v-if="p.plan_day && ['approved', 'auto_picked', 'posted'].includes(p.status ?? '')" class="text-muted">for {{ p.plan_day }} {{ p.slot || '' }}</span>
            <span v-if="p.status" class="text-xs text-dimmed">{{ p.status_by_label }}, {{ ago(p.status_at) }}</span>
          </div>
          <UAlert v-if="p.error" color="error" variant="subtle" icon="i-lucide-circle-alert" :description="p.error" />
          <dl class="space-y-2">
            <div v-for="[k, v] in whyRows" :key="k">
              <dt class="text-xs font-semibold text-muted">
                {{ k }}
              </dt>
              <dd class="break-words">
                <ULink v-if="v.startsWith('http')" :to="v" target="_blank" class="text-primary">
                  {{ v }}
                </ULink>
                <template v-else>
                  {{ v }}
                </template>
              </dd>
            </div>
          </dl>
          <div v-if="p.posting.length && ['approved', 'auto_picked', 'posted'].includes(p.status ?? '')" class="space-y-1">
            <p class="text-xs font-semibold text-muted">
              Posting
            </p>
            <p v-for="pl in p.posting" :key="pl.key">
              {{ pl.label }}: {{ postingLine(pl.state, pl.at, pl.auto) }}
              <ULink v-if="pl.url" :to="pl.url" target="_blank" class="text-primary">link</ULink>
            </p>
          </div>
          <div v-if="resultRows.length" class="space-y-1">
            <p class="text-xs font-semibold text-muted">
              How it did
            </p>
            <p v-for="r in resultRows" :key="r.key">
              {{ r.label }}: <span class="font-semibold">{{ compact(r.s.views) }}</span> views, {{ compact(r.s.likes) }} likes
            </p>
          </div>
          <div class="flex flex-wrap gap-2 pt-1">
            <UButton :to="`/p/${encodeURIComponent(p.id)}`" icon="i-lucide-panel-top-open" label="Clip page" color="neutral" variant="soft" size="sm" />
            <UButton v-if="p.can_edit" :to="`/edit/${encodeURIComponent(p.id)}`" icon="i-lucide-scissors" label="Edit video" color="neutral" variant="soft" size="sm" />
            <UButton v-if="!p.video_deleted" :to="withDownload(p.video_url)" external icon="i-lucide-download" label="Download" color="neutral" variant="soft" size="sm" />
            <UButton v-if="!p.video_deleted" :to="withDownload(p.clean_url)" external icon="i-lucide-captions-off" label="No captions" color="neutral" variant="soft" size="sm" />
            <UButton :to="`/c/${encodeURIComponent(p.id)}`" icon="i-lucide-clipboard-check" label="Clip review" color="neutral" variant="ghost" size="sm" />
          </div>
          <p class="text-xs text-muted">
            Publishing, Done and adding how it did are on the clip page.
          </p>
        </template>

        <template v-else>
          <p><span class="font-semibold">Streamer (captions):</span> {{ p.caption_text || 'none' }}</p>
          <p><span class="font-semibold">Everything heard:</span> {{ p.transcript || 'none' }}</p>
          <div v-if="p.history.length" class="space-y-1">
            <p class="text-xs font-semibold text-muted">
              Feedback on this clip
            </p>
            <p v-for="(h, i) in p.history" :key="i">
              <span class="text-dimmed">{{ ago(h.t) }}</span> {{ h.text }}
            </p>
          </div>
        </template>
      </div>
    </template>
  </UDrawer>
</template>
