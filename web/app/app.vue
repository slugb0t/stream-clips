<template>
  <UApp :toaster="{ position: 'top-center', duration: 3000 }">
    <NuxtLoadingIndicator color="var(--color-brand-500)" />
    <NuxtLayout>
      <NuxtPage />
    </NuxtLayout>
    <ConfirmHost />
  </UApp>
</template>
