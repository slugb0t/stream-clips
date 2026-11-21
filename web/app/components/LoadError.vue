<script setup lang="ts">
defineProps<{ message: string }>()
defineEmits<{ retry: [] }>()
</script>

<template>
  <UAlert
    color="error"
    variant="subtle"
    icon="i-lucide-circle-alert"
    title="Could not load"
    :description="message"
    :actions="[{ label: 'Try again', color: 'error', variant: 'outline', onClick: () => $emit('retry') }]"
  />
</template>
