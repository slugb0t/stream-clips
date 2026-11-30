<script setup lang="ts">
import type { PostingGoal, SettingsData } from '~/utils/types'

const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ saved: [value: PostingGoal] }>()
const { data, error, status, refresh } = await useFetch<SettingsData>('/api/settings', { immediate: false, watch: false })
watch(open, value => { if (value) refresh() }, { immediate: true })
function saved(value: PostingGoal) {
  emit('saved', value)
  open.value = false
}
</script>

<template>
  <UModal v-model:open="open" title="Your daily posting goal" description="Choose a target or post at your own pace. This is the same goal used in Settings.">
    <template #body>
      <LoadError v-if="error" message="Your posting goal could not be loaded." @retry="refresh()" />
      <PostingGoalCard v-else-if="data && status !== 'pending'" :value="data.goal" :automatic-on="data.autopost.on" @saved="saved" />
      <USkeleton v-else class="h-64 rounded-xl" />
    </template>
  </UModal>
</template>
