<script setup lang="ts">
// A round button on the feed's right side, its label underneath, readable over any video.
withDefaults(defineProps<{
  icon: string
  label: string
  on?: boolean
  color?: 'success' | 'error' | 'primary' | 'neutral'
  loading?: boolean
  disabled?: boolean
  count?: number | null
}>(), { on: false, color: 'neutral', loading: false, disabled: false, count: null })
const emit = defineEmits<{ click: [] }>()

// a tap or mouse click leaves no focus behind, so space (pause) cannot press it again
function clicked(e: MouseEvent) {
  if (e.detail > 0) (e.currentTarget as HTMLElement).blur()
  emit('click')
}

const FILL = { success: 'bg-success text-white', error: 'bg-error text-white', primary: 'bg-primary text-white', neutral: 'bg-white text-black' }
</script>

<template>
  <button
    type="button"
    class="group flex w-14 flex-col items-center gap-1 text-white disabled:opacity-45"
    :disabled="disabled || loading"
    :aria-label="label"
    :aria-pressed="color === 'neutral' ? undefined : on"
    @click="clicked"
  >
    <span
      class="relative flex size-12 items-center justify-center rounded-full shadow-lg shadow-black/30 transition active:scale-90"
      :class="on ? FILL[color] : 'bg-black/40 backdrop-blur-md group-hover:bg-black/60 lg:bg-white/10 lg:group-hover:bg-white/20'"
    >
      <UIcon :name="loading ? 'i-lucide-loader-circle' : icon" class="size-6" :class="loading ? 'animate-spin' : ''" />
      <span
        v-if="count"
        class="absolute -right-1 -top-1 min-w-5 rounded-full bg-white px-1 text-center text-[10px] font-bold leading-5 text-black"
      >{{ count > 99 ? '99+' : count }}</span>
    </span>
    <span class="text-[11px] font-semibold leading-tight [text-shadow:0_1px_3px_rgb(0_0_0/0.9)]">{{ label }}</span>
  </button>
</template>
