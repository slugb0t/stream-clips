<script setup lang="ts">
const props = defineProps<{ title: string, icon?: string, defaultOpen?: boolean, count?: number }>()
const open = ref(props.defaultOpen ?? false)
</script>

<template>
  <UCollapsible v-model:open="open" class="rounded-xl border border-default bg-elevated/40">
    <button type="button" class="flex w-full items-center gap-2 px-4 py-3 text-left">
      <UIcon v-if="icon" :name="icon" class="size-4 text-muted" />
      <span class="flex-1 text-sm font-semibold">{{ title }}</span>
      <UBadge v-if="count" :label="String(count)" color="neutral" variant="subtle" size="sm" />
      <UIcon name="i-lucide-chevron-down" class="size-4 text-muted transition-transform" :class="open && 'rotate-180'" />
    </button>
    <template #content>
      <div class="border-t border-default px-4 py-3 text-sm">
        <slot />
      </div>
    </template>
  </UCollapsible>
</template>
