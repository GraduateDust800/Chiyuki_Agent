<script setup>
import { computed, ref } from 'vue'
import Avatar from './Avatar.vue'
import Icon from './Icon.vue'
import { chatTime } from '../utils'

const props = defineProps({
  chats: { type: Array, default: () => [] },
  selectedKey: { type: String, default: '' },
  loading: { type: Boolean, default: false },
  error: { type: String, default: '' },
})

const emit = defineEmits(['select', 'delete', 'refresh'])

const search = ref('')

const filtered = computed(() => {
  const needle = search.value.trim().toLowerCase()
  if (!needle) return props.chats
  return props.chats.filter((chat) => {
    const haystack = `${chat.name || ''} ${chat.target_id || ''} ${
      chat.preview || ''
    }`.toLowerCase()
    return haystack.includes(needle)
  })
})

function kindLabel(chat) {
  return chat.kind === 'group' ? '群' : '私'
}
</script>

<template>
  <section class="chat-list pane-inner">
    <div class="list-head">
      <label class="search">
        <Icon name="search" :size="15" />
        <input
          v-model="search"
          type="search"
          placeholder="搜索群名或号码"
          enterkeyhint="search"
          autocomplete="off"
        />
      </label>
      <div class="list-count" v-if="!loading">{{ filtered.length }} 个会话</div>
    </div>

    <div class="chat-items">
      <p v-if="error" class="empty error">{{ error }}</p>
      <p v-else-if="!loading && !filtered.length" class="empty">
        暂无会话，等群里有消息后出现
      </p>

      <div
        v-for="chat in filtered"
        :key="chat.key"
        class="chat-item"
        :class="{ active: chat.key === selectedKey }"
        role="button"
        tabindex="0"
        @click="emit('select', chat.key)"
        @keydown.enter.prevent="emit('select', chat.key)"
        @keydown.space.prevent="emit('select', chat.key)"
      >
        <Avatar
          :name="chat.name"
          :id="chat.target_id"
          :kind="chat.kind === 'group' ? 'group' : 'user'"
          :size="44"
        />
        <span class="chat-main">
          <span class="chat-toprow">
            <span class="chat-name">{{ chat.name }}</span>
            <span class="kind-chip">{{ kindLabel(chat) }}</span>
            <time class="chat-time">{{ chatTime(chat.updated_at) }}</time>
          </span>
          <span class="chat-preview">{{
            chat.preview || (chat.message_count ? '（无文本内容）' : '暂无消息')
          }}</span>
          <span class="chat-foot">
            <span class="chip tiny">{{ chat.message_count || 0 }} 条消息</span>
            <span class="uid">{{ chat.target_id }}</span>
          </span>
        </span>
        <button
          class="chat-delete"
          type="button"
          title="删除会话记录"
          :aria-label="`删除 ${chat.name} 的会话记录`"
          @click.stop="emit('delete', chat)"
        >
          <Icon name="trash" :size="15" />
        </button>
      </div>
    </div>

    <button class="list-refresh" type="button" @click="emit('refresh')">
      <Icon name="refresh" :size="14" />
      刷新列表
    </button>
  </section>
</template>
