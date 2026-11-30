<script setup lang="ts">
defineProps<{ title: string, icon: string, description?: string }>()
</script>

<template>
  <section class="settings-section space-y-5 rounded-2xl border border-default bg-elevated/20 p-4 sm:p-6">
    <header class="flex items-center gap-4 border-b border-default pb-5">
      <span class="grid size-12 shrink-0 place-items-center rounded-2xl border border-primary/20 bg-primary/10 text-primary"><UIcon :name="icon" class="size-7" /></span>
      <div class="min-w-0 flex-1"><h2 class="font-display text-lg font-extrabold">{{ title }}</h2><p v-if="description" class="mt-1 text-sm text-muted">{{ description }}</p></div>
      <slot name="trailing" />
    </header>
    <slot />
  </section>
</template>

<style scoped>
.settings-section { scroll-margin-top: calc(8rem + env(safe-area-inset-top)); }
</style>
