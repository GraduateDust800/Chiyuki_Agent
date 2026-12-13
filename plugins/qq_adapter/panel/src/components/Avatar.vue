<script setup>
import { computed, ref, watch } from 'vue'
import { avatarUrl } from '../api'
import { hueFor, initial } from '../utils'

const props = defineProps({
  name: { type: String, default: '' },
  id: { type: [String, Number], default: '' },
  kind: { type: String, default: 'user' },
  size: { type: Number, default: 36 },
  self: { type: Boolean, default: false },
})

const failed = ref(false)

watch(
  () => [props.id, props.kind, props.size],
  () => {
    failed.value = false
  }
)

const src = computed(() => {
  if (!props.id || failed.value) return ''
  return avatarUrl(props.kind, props.id, Math.min(200, props.size * 3))
})

const hue = computed(() => hueFor(props.id || props.name))
const style = computed(() => ({
  width: `${props.size}px`,
  height: `${props.size}px`,
  fontSize: `${Math.max(11, Math.round(props.size * 0.36))}px`,
  '--fallback-a': `hsl(${hue.value} 68% 58%)`,
  '--fallback-b': `hsl(${(hue.value + 48) % 360} 72% 46%)`,
}))
</script>

<template>
  <span class="avatar" :class="{ self }" :style="style" :title="name">
    <img
      v-if="src"
      class="avatar-img"
      :src="src"
      alt=""
      loading="lazy"
      decoding="async"
      referrerpolicy="no-referrer"
      @error="failed = true"
    />
    <span v-else class="avatar-text">{{ initial(name) }}</span>
  </span>
</template>
