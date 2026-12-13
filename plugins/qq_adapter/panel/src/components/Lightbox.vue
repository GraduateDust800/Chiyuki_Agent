<script setup>
import { onBeforeUnmount, onMounted, watch } from 'vue'
import Icon from './Icon.vue'

const props = defineProps({
  src: { type: String, default: '' },
})
const emit = defineEmits(['close'])

function onKey(event) {
  if (event.key === 'Escape') emit('close')
}

onMounted(() => window.addEventListener('keydown', onKey))
onBeforeUnmount(() => window.removeEventListener('keydown', onKey))

watch(
  () => props.src,
  (value) => {
    document.body.classList.toggle('no-scroll', Boolean(value))
  }
)

onBeforeUnmount(() => document.body.classList.remove('no-scroll'))
</script>

<template>
  <div v-if="src" class="lightbox" role="dialog" aria-modal="true" @click.self="emit('close')">
    <div class="lightbox-inner">
      <img :src="src" alt="" referrerpolicy="no-referrer" />
      <div class="lightbox-actions">
        <a class="icon-btn" :href="src" target="_blank" rel="noopener noreferrer" title="新窗口打开">
          <Icon name="link" :size="16" />
        </a>
        <a class="icon-btn" :href="src" download title="下载">
          <Icon name="download" :size="16" />
        </a>
        <button class="icon-btn" type="button" title="关闭" @click="emit('close')">
          <Icon name="close" :size="16" />
        </button>
      </div>
    </div>
  </div>
</template>
