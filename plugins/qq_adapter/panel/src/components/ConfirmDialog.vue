<script setup>
import Icon from './Icon.vue'

defineProps({
  open: { type: Boolean, default: false },
  title: { type: String, default: '确认操作' },
  message: { type: String, default: '' },
  confirmText: { type: String, default: '确定' },
  cancelText: { type: String, default: '取消' },
  danger: { type: Boolean, default: false },
  busy: { type: Boolean, default: false },
})
const emit = defineEmits(['confirm', 'cancel'])
</script>

<template>
  <div v-if="open" class="modal-backdrop" @click.self="emit('cancel')">
    <div class="modal" role="dialog" aria-modal="true">
      <div class="modal-head">
        <span class="modal-icon" :class="{ danger }">
          <Icon :name="danger ? 'trash' : 'check'" :size="18" />
        </span>
        <div class="modal-titles">
          <h3 class="modal-title">{{ title }}</h3>
          <p class="modal-desc">{{ message }}</p>
        </div>
      </div>
      <div class="modal-actions">
        <button class="btn ghost" type="button" @click="emit('cancel')">
          {{ cancelText }}
        </button>
        <button
          class="btn"
          :class="{ danger }"
          type="button"
          :disabled="busy"
          @click="emit('confirm')"
        >
          {{ busy ? '处理中…' : confirmText }}
        </button>
      </div>
    </div>
  </div>
</template>
