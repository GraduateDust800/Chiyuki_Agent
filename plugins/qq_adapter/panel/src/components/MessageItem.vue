<script setup>
import { computed } from 'vue'
import Avatar from './Avatar.vue'
import RichContent from './RichContent.vue'
import { clockTime, fullTime, messageId, shortId, idTooltip, copyText, toast } from '../utils'

const props = defineProps({
  msg: { type: Object, required: true },
  prev: { type: Object, default: null },
  showIds: { type: Boolean, default: true },
  selfId: { type: String, default: '' },
  selfName: { type: String, default: '千雪' },
})

const emit = defineEmits(['image', 'jump'])

const isAssistant = computed(() => props.msg.role === 'assistant')

const displayName = computed(
  () => props.msg.name || (isAssistant.value ? props.selfName : '未知用户')
)

const avatarId = computed(() =>
  isAssistant.value ? props.selfId : String(props.msg.user_id || '')
)

const compact = computed(() => {
  const prev = props.prev
  if (!prev) return false
  if (prev.role !== props.msg.role) return false
  if ((prev.name || '') !== (props.msg.name || '')) return false
  if ((prev.user_id || '') !== (props.msg.user_id || '')) return false
  const a = new Date(prev.time || 0).getTime()
  const b = new Date(props.msg.time || 0).getTime()
  if (!Number.isFinite(a) || !Number.isFinite(b)) return false
  return Math.abs(b - a) <= 5 * 60 * 1000
})

const anchor = computed(() =>
  String(props.msg.qq_id || props.msg.mid || '')
)

const idText = computed(() => messageId(props.msg))
const short = computed(() => shortId(props.msg))
const tooltip = computed(() => {
  const lines = [fullTime(props.msg.time)]
  const ids = idTooltip(props.msg)
  if (ids) lines.push(ids)
  return lines.join('\n')
})

async function copyId() {
  if (!idText.value) return
  const ok = await copyText(idText.value)
  toast(ok ? `已复制消息 ID：${idText.value}` : '复制失败', ok ? 'ok' : 'error')
}
</script>

<template>
  <div
    class="msg"
    :class="{ assistant: isAssistant, compact, 'has-id': showIds }"
    :data-anchor="anchor"
    :data-mid="msg.mid || ''"
    :data-qqid="msg.qq_id || ''"
  >
    <div class="msg-avatar-slot">
      <Avatar
        v-if="!compact"
        :name="displayName"
        :id="avatarId"
        :size="isAssistant ? 36 : 34"
        :self="isAssistant"
      />
    </div>

    <div class="msg-col">
      <div class="msg-meta" v-if="!compact">
        <span class="msg-sender">{{ displayName }}</span>
        <span v-if="isAssistant" class="kind-badge">AI</span>
        <time class="msg-time" :title="tooltip">{{ clockTime(msg.time) }}</time>
      </div>

      <div class="bubble">
        <RichContent
          :segments="msg.segments || []"
          :content="msg.content || ''"
          :self-name="selfName"
          @image="(src) => emit('image', src)"
          @jump="(target) => emit('jump', target)"
        />
        <div class="bubble-foot" v-if="showIds && short">
          <button
            class="msg-id"
            type="button"
            :title="tooltip + '\n点击复制'"
            @click="copyId"
          >
            <span class="msg-id-hash">#</span>{{ short }}
          </button>
          <time v-if="compact" class="msg-time inline">{{ clockTime(msg.time) }}</time>
        </div>
      </div>
    </div>
  </div>
</template>
