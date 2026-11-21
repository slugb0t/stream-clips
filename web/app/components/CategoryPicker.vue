<script setup lang="ts">
import { useDebounceFn } from '@vueuse/core'
import type { Category } from '~/utils/types'
import { errorText } from '~/utils/text'

// The Twitch categories a streamer is recorded in: the picked ones as chips, quick picks (the
// default category, what they streamed last, categories other streamers use) and a search on
// Twitch. At least one stays picked.
const props = defineProps<{ suggestions?: (Category | null | undefined)[] }>()
const picked = defineModel<Category[]>({ required: true })

const query = ref('')
const results = ref<Category[]>([])
const searching = ref(false)
const searchError = ref('')

const quick = computed(() => {
  const seen = new Set(picked.value.map(c => c.id))
  const out: Category[] = []
  for (const c of props.suggestions ?? []) {
    if (c && !seen.has(c.id)) {
      seen.add(c.id)
      out.push(c)
    }
  }
  return out
})

function add(c: Category) {
  if (!picked.value.some(p => p.id === c.id)) picked.value = [...picked.value, { id: c.id, name: c.name }]
}

function drop(c: Category) {
  if (picked.value.length > 1) picked.value = picked.value.filter(p => p.id !== c.id)
}

const search = useDebounceFn(async (text: string) => {
  if (text.trim().length < 2) {
    results.value = []
    searching.value = false
    return
  }
  try {
    const res = await $fetch<{ categories: Category[] }>('/api/twitch/categories', { query: { q: text } })
    if (text === query.value) results.value = res.categories
    searchError.value = ''
  } catch (e) {
    searchError.value = errorText(e)
  } finally {
    if (text === query.value) searching.value = false
  }
}, 350)

watch(query, (text) => {
  searching.value = text.trim().length >= 2
  search(text)
})
</script>

<template>
  <div class="space-y-3">
    <div class="flex flex-wrap gap-1.5">
      <UBadge
        v-for="c in picked"
        :key="c.id"
        color="primary"
        variant="subtle"
        size="lg"
        class="max-w-full gap-1"
      >
        <span class="truncate">{{ c.name }}</span>
        <button
          v-if="picked.length > 1"
          type="button"
          class="-mr-1 rounded p-0.5 hover:bg-primary/20"
          :aria-label="`Remove ${c.name}`"
          @click="drop(c)"
        >
          <UIcon name="i-lucide-x" class="size-3.5" />
        </button>
      </UBadge>
    </div>
    <div v-if="quick.length" class="flex flex-wrap gap-1.5">
      <UButton
        v-for="c in quick"
        :key="c.id"
        :label="c.name"
        icon="i-lucide-plus"
        size="xs"
        color="neutral"
        variant="outline"
        class="max-w-full"
        @click="add(c)"
      />
    </div>
    <UInput
      v-model="query"
      icon="i-lucide-search"
      placeholder="Find a category on Twitch"
      :loading="searching"
      class="w-full"
      autocomplete="off"
    />
    <p v-if="searchError" class="text-xs text-error">
      {{ searchError }}
    </p>
    <div v-if="results.length" class="divide-y divide-default overflow-hidden rounded-lg border border-default">
      <button
        v-for="c in results"
        :key="c.id"
        type="button"
        class="flex w-full items-center gap-2 px-3 py-2 text-left text-sm hover:bg-elevated disabled:opacity-50"
        :disabled="picked.some(p => p.id === c.id)"
        @click="add(c)"
      >
        <UIcon :name="picked.some(p => p.id === c.id) ? 'i-lucide-check' : 'i-lucide-plus'" class="size-4 shrink-0 text-primary" />
        <span class="min-w-0 truncate">{{ c.name }}</span>
      </button>
    </div>
  </div>
</template>
