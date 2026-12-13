<script setup>
import { computed } from 'vue'

const props = defineProps({
  kind: { type: String, default: 'tool' }, // tool | plugin
  items: { type: Array, default: () => [] },
  loading: { type: Boolean, default: false },
  error: { type: String, default: '' },
})

const emit = defineEmits(['toggle'])

const isPlugin = computed(() => props.kind === 'plugin')

const title = computed(() => (isPlugin.value ? '全局插件' : 'QQ 工具'))
const subtitle = computed(() =>
  isPlugin.value
    ? '启用/禁用会立即加载或卸载插件，并持久化到 plugins/config/disabled_plugins'
    : '关闭后该工具不会再暴露给模型（立即生效，无需重启）'
)

const enabledCount = computed(() => props.items.filter((item) => item.enabled).length)

function confirmToggle(item) {
  if (item.locked) return
  emit('toggle', item, !item.enabled)
}
</script>

<template>
  <section class="pane">
    <div class="pane-head">
      <div>
        <h2 class="pane-title">{{ title }}</h2>
        <p class="pane-sub">{{ subtitle }}</p>
      </div>
      <div class="pane-actions">
        <span class="chip tiny">{{ enabledCount }} / {{ items.length }} 已启用</span>
      </div>
    </div>

    <div class="pane-scroll toggle-list">
      <p v-if="error" class="empty error">{{ error }}</p>
      <p v-else-if="loading && !items.length" class="empty">加载中…</p>
      <p v-else-if="!items.length" class="empty">
        未获取到{{ isPlugin ? '插件' : '工具' }}列表
      </p>

      <div
        v-for="item in items"
        :key="item.name"
        class="toggle-row"
        :class="{ off: !item.enabled, locked: item.locked }"
      >
        <div class="toggle-main">
          <div class="toggle-name">
            <span class="mono">{{ item.name }}</span>
            <span v-if="!isPlugin && !item.registered" class="chip tiny warn">未注册</span>
            <span v-if="item.locked" class="chip tiny">受保护</span>
            <span v-if="isPlugin && item.origin === 'remote'" class="chip tiny">
              远程{{ item.available === false ? ' · 离线' : '' }}
            </span>
          </div>
          <p class="toggle-desc" v-if="item.description">{{ item.description }}</p>
        </div>
        <button
          class="switch"
          type="button"
          role="switch"
          :aria-checked="item.enabled ? 'true' : 'false'"
          :aria-label="`${item.enabled ? '禁用' : '启用'} ${item.name}`"
          :disabled="item.locked"
          :class="{ on: item.enabled }"
          @click="confirmToggle(item)"
        >
          <span class="switch-thumb"></span>
        </button>
      </div>
    </div>
  </section>
</template>
