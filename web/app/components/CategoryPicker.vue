<script setup lang="ts">
import { useDebounceFn } from '@vueuse/core'
import type { Category } from '~/utils/types'
import { errorText } from '~/utils/text'

// The Twitch categories a streamer is recorded in: the picked ones as chips, quick picks (the
// default category, what they streamed last, categories other streamers use) and a search on
// Twitch. With `top`, Twitch's top categories right now as box art tiles, the way Twitch's Browse
// page shows them (tap to pick or unpick). At least one stays picked.
const props = defineProps<{ suggestions?: (Category | null | undefined)[], top?: boolean }>()
const picked = defineModel<Category[]>({ required: true })

const query = ref('')
const results = ref<Category[]>([])
const searching = ref(false)
const searchError = ref('')

// box art by category id, from the search and the top list, for the chips too
const art = reactive<Record<string, string>>({})
function remember(cats: Category[]) {
  for (const c of cats) if (c.box_art) art[c.id] = c.box_art
}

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

function isPicked(c: Category) {
  return picked.value.some(p => p.id === c.id)
}

function add(c: Category) {
  if (!isPicked(c)) picked.value = [...picked.value, { id: c.id, name: c.name }]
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
    remember(res.categories)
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

// Twitch's top categories (the server keeps the list for half an hour)
const TOP_FIRST = 12
const topCats = ref<Category[]>([])
const topError = ref('')
const topAll = ref(false)
const topShown = computed(() => (topAll.value ? topCats.value : topCats.value.slice(0, TOP_FIRST)))
async function loadTop() {
  topError.value = ''
  try {
    topCats.value = (await $fetch<{ categories: Category[] }>('/api/twitch/top')).categories
    remember(topCats.value)
  } catch (e) {
    topError.value = errorText(e)
  }
}
onMounted(() => {
  if (props.top) loadTop()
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
        class="max-w-full gap-1.5"
      >
        <img v-if="art[c.id]" :src="art[c.id]" alt="" class="-my-0.5 -ml-1 h-6 w-[18px] shrink-0 rounded-sm object-cover" referrerpolicy="no-referrer">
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
        class="flex w-full items-center gap-2.5 px-3 py-1.5 text-left text-sm hover:bg-elevated disabled:opacity-50"
        :disabled="isPicked(c)"
        @click="add(c)"
      >
        <span class="grid h-8 w-6 shrink-0 place-items-center overflow-hidden rounded-sm bg-accented/50"><img v-if="c.box_art" :src="c.box_art" alt="" loading="lazy" class="size-full object-cover" referrerpolicy="no-referrer"><UIcon v-else name="i-lucide-gamepad-2" class="size-4 text-muted" /></span>
        <span class="min-w-0 flex-1 truncate">{{ c.name }}</span>
        <UIcon :name="isPicked(c) ? 'i-lucide-check' : 'i-lucide-plus'" class="size-4 shrink-0 text-primary" />
      </button>
    </div>

    <div v-if="top && !query.trim()" class="space-y-2 pt-1">
      <p class="text-xs font-semibold uppercase tracking-wide text-muted">
        Top on Twitch right now
      </p>
      <p v-if="topError" class="text-xs text-error">
        {{ topError }}
        <UButton label="Try again" size="xs" color="neutral" variant="link" class="px-1" @click="loadTop" />
      </p>
      <div v-else class="grid grid-cols-3 gap-x-2 gap-y-3 sm:grid-cols-4">
        <template v-if="topCats.length">
          <button
            v-for="c in topShown"
            :key="c.id"
            type="button"
            class="group flex min-w-0 flex-col self-start text-left"
            :aria-pressed="isPicked(c)"
            :title="isPicked(c) ? (picked.length > 1 ? `Remove ${c.name}` : `${c.name} (at least one stays picked)`) : `Add ${c.name}`"
            @click="isPicked(c) ? drop(c) : add(c)"
          >
            <span
              class="relative block w-full overflow-hidden rounded-lg ring-2 transition"
              :class="isPicked(c) ? 'ring-primary' : 'ring-transparent group-hover:ring-accented'"
            >
              <img
                :src="c.box_art"
                alt=""
                loading="lazy"
                class="aspect-[3/4] w-full bg-accented/50 object-cover transition group-hover:scale-[1.03]"
                referrerpolicy="no-referrer"
              >
              <span v-if="isPicked(c)" class="absolute right-1 top-1 flex size-6 items-center justify-center rounded-full bg-primary text-inverted shadow">
                <UIcon name="i-lucide-check" class="size-4" />
              </span>
            </span>
            <span class="mt-1 line-clamp-2 min-h-8 text-xs font-medium leading-4" :class="isPicked(c) ? 'text-primary' : ''">{{ c.name }}</span>
          </button>
        </template>
        <template v-else>
          <USkeleton v-for="i in 8" :key="i" class="aspect-[3/4] w-full rounded-lg" />
        </template>
      </div>
      <UButton
        v-if="topCats.length > TOP_FIRST"
        :label="topAll ? 'Show fewer' : `Show all ${topCats.length}`"
        :icon="topAll ? 'i-lucide-chevron-up' : 'i-lucide-chevron-down'"
        size="xs"
        color="neutral"
        variant="ghost"
        @click="topAll = !topAll"
      />
    </div>
  </div>
</template>
