<script setup lang="ts">
const state = useConfirmState()

function close(ok: boolean) {
  const resolve = state.resolve
  state.resolve = null
  state.open = false
  resolve?.(ok)
}

watch(() => state.open, (open) => {
  if (!open && state.resolve) close(false)
})
</script>

<template>
  <UModal v-model:open="state.open" :title="state.opts.title" :description="state.opts.description">
    <template #footer>
      <div class="flex w-full justify-end gap-2">
        <UButton color="neutral" variant="ghost" label="Cancel" @click="close(false)" />
        <UButton :color="state.opts.color || 'primary'" :label="state.opts.confirmLabel || 'OK'" @click="close(true)" />
      </div>
    </template>
  </UModal>
</template>
