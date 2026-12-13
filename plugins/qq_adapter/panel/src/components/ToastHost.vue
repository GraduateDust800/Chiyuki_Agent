<script setup>
import { dismissToast, toasts } from '../utils'
</script>

<template>
  <div class="toast-host" aria-live="polite">
    <button
      v-for="item in toasts"
      :key="item.id"
      type="button"
      class="toast"
      :class="item.type"
      @click="dismissToast(item.id)"
    >
      {{ item.message }}
    </button>
  </div>
</template>
