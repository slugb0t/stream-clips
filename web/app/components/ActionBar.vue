<script setup lang="ts">
// The decision buttons of a detail page, fixed at the bottom within reach of a thumb. Buttons
// share the width and shrink on narrow phones (see .action-bar in main.css), so the bar never
// sticks out past the screen.
</script>

<template>
  <div class="fixed inset-x-0 bottom-0 z-40 border-t border-default bg-default/90 pb-[env(safe-area-inset-bottom)] backdrop-blur lg:left-60">
    <div class="action-bar mx-auto flex max-w-6xl gap-2 px-4 py-2.5">
      <slot />
    </div>
  </div>
</template>
