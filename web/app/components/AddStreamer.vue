<script setup lang="ts">
import { useMediaQuery } from '@vueuse/core'
import type { Category, TwitchUser } from '~/utils/types'
import { errorText } from '~/utils/text'

// Add a streamer to the watch list: check the Twitch account (it must exist), pick the categories
// they are recorded in (the default one, twitch.category_name, to start), then start watching.
// From Find streamers it opens with a login already filled in and checked (initialLogin), and
// the category of the tab it came from picked (initialCategories).
const props = defineProps<{
  defaultCategory: Category | null
  inUse: Category[]
  full: boolean
  initialLogin?: string
  initialCategories?: Category[]
}>()
const open = defineModel<boolean>('open', { required: true })
const emit = defineEmits<{ added: [] }>()

const api = useApi()
const wide = useMediaQuery('(min-width: 1024px)')
const login = ref('')
const checking = ref(false)
const user = ref<TwitchUser | null>(null)
const picked = ref<Category[]>([])
const saving = ref(false)

const canAdd = computed(() => !!user.value?.ok && !user.value.watched && !user.value.removing && picked.value.length > 0 && !props.full)
const suggestions = computed(() => [
  props.defaultCategory,
  user.value?.live?.game_id ? { id: user.value.live.game_id, name: user.value.live.game } : null,
  user.value?.last_category,
  ...props.inUse
])

watch(open, (o) => {
  if (o) {
    login.value = props.initialLogin ?? ''
    user.value = null
    const start = props.initialCategories?.length ? props.initialCategories : props.defaultCategory ? [props.defaultCategory] : []
    picked.value = start.map(c => ({ id: c.id, name: c.name }))
    if (login.value) check()
  }
}, { immediate: true })

async function check() {
  if (!login.value.trim()) return
  checking.value = true
  try {
    user.value = await $fetch<TwitchUser>('/api/twitch/user', { query: { login: login.value } })
  } catch (e) {
    user.value = { ok: false, error: errorText(e) }
  } finally {
    checking.value = false
  }
}

async function add() {
  if (!user.value?.ok || !canAdd.value) return
  saving.value = true
  const res = await api.post<{ ok: boolean, message: string }>('/api/streamers', {
    action: 'add', login: user.value.login, categories: picked.value
  })
  saving.value = false
  if (res?.ok) {
    api.done(res.message)
    open.value = false
    emit('added')
  }
}

const typeLabel: Record<string, string> = { partner: 'Partner', affiliate: 'Affiliate' }
</script>

<template>
  <UDrawer
    v-model:open="open"
    :direction="wide ? 'right' : 'bottom'"
    title="Add a streamer"
    description="They are recorded when live in one of their categories."
    :ui="{ content: wide ? 'w-[28rem] max-w-full' : 'max-h-[92dvh]' }"
  >
    <template #body>
      <div class="space-y-4 pb-[env(safe-area-inset-bottom)]">
        <form class="flex gap-2" @submit.prevent="check">
          <UInput
            v-model="login"
            placeholder="Twitch login or link"
            icon="i-lucide-twitch"
            class="min-w-0 flex-1"
            autocapitalize="none"
            autocomplete="off"
            :spellcheck="false"
          />
          <UButton type="submit" label="Check" :loading="checking" :disabled="!login.trim()" />
        </form>

        <UAlert v-if="full" color="warning" variant="subtle" icon="i-lucide-circle-alert" title="The watch list is full" description="Remove someone first." />

        <template v-if="user">
          <UAlert v-if="!user.ok" color="error" variant="subtle" icon="i-lucide-user-x" :title="user.error" />
          <div v-else class="space-y-3 rounded-xl border border-default bg-elevated/40 p-3">
            <div class="flex items-start gap-3">
              <UAvatar :alt="user.name" size="lg" />
              <div class="min-w-0 flex-1">
                <div class="flex flex-wrap items-center gap-1.5">
                  <span class="font-display font-bold">{{ user.name }}</span>
                  <UBadge v-if="user.type" :label="typeLabel[user.type] || user.type" color="neutral" variant="subtle" size="sm" />
                  <UBadge v-if="user.live" :label="`Live: ${user.live.game}`" color="error" variant="subtle" size="sm" />
                </div>
                <p class="text-xs text-muted">
                  twitch.tv/{{ user.login }}<span v-if="user.created"> · on Twitch since {{ user.created.slice(0, 4) }}</span>
                  <span v-if="user.live"> · {{ user.live.viewers.toLocaleString() }} viewers</span>
                </p>
                <p v-if="user.description" class="mt-1 line-clamp-2 text-xs text-muted">
                  {{ user.description }}
                </p>
              </div>
            </div>
            <UAlert v-if="user.watched" color="info" variant="subtle" icon="i-lucide-check" title="Already on the watch list" />
            <UAlert v-else-if="user.removing" color="warning" variant="subtle" icon="i-lucide-loader" title="Still being removed" description="Try again in a minute." />
            <p v-else-if="user.removed_before" class="text-xs text-muted">
              Removed before: they start fresh, with no old clips or ratings.
            </p>
          </div>

          <div v-if="user.ok && !user.watched && !user.removing">
            <p class="mb-2 text-sm font-semibold">
              Record them in
            </p>
            <CategoryPicker v-model="picked" :suggestions="suggestions" />
          </div>
        </template>
      </div>
    </template>
    <template #footer>
      <div class="flex gap-2 pb-[env(safe-area-inset-bottom)]">
        <UButton label="Cancel" color="neutral" variant="ghost" class="flex-1 justify-center" @click="open = false" />
        <UButton
          label="Start watching"
          icon="i-lucide-plus"
          class="flex-1 justify-center"
          :loading="saving"
          :disabled="!canAdd"
          @click="add"
        />
      </div>
    </template>
  </UDrawer>
</template>
