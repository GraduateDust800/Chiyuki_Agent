<template>
  <div
    class="agent-card"
    :class="{ selected: isSelected, [`status-${agent.status}`]: true }"
    @click="select"
  >
    <div class="card-top">
      <div class="card-info">
        <div class="card-name">{{ agent.name }}</div>
        <div class="card-id">{{ agent.agent_id }}</div>
        <div v-if="agent.model" class="card-model">
          {{ agent.model }}<span v-if="agent.vision_capable"> · vision</span>
        </div>
      </div>
      <div class="card-badge" :class="agent.status">
        <span v-if="agent.status === 'thinking'" class="spinner"></span>
        {{ statusLabel }}
      </div>
    </div>
    <div class="card-prompt">{{ truncatedPrompt }}</div>
    <div class="card-footer">
      <span class="card-stat">
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M21 15a2 2 0 01-2 2H7l-4 4V5a2 2 0 012-2h14a2 2 0 012 2z"/>
        </svg>
        {{ turnsText }}
      </span>
      <span v-if="agent.status === 'thinking'" class="card-stat live">
        <span class="live-dot"></span> {{ $t('status_thinking_live', 'Thinking...') }}
      </span>
      <span v-else-if="agent.status === 'done'" class="card-stat done">
        {{ $t('complete_label', 'Complete') }}
      </span>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { store } from '../store.js'
import { useT } from './useI18n.js'

const props = defineProps({
  agent: { type: Object, required: true },
})

const { $t } = useT()

const isSelected = computed(() => store.selectedAgentId === props.agent.agent_id)

const statusLabel = computed(() => {
  const map = {
    idle: $t('status_idle', 'Idle'),
    thinking: $t('status_thinking', 'Active'),
    done: $t('status_done', 'Done'),
    error: $t('status_error', 'Error'),
  }
  return map[props.agent.status] || map.idle
})

const truncatedPrompt = computed(() => {
  const s = props.agent.system_prompt || ''
  return s.length > 70 ? s.substring(0, 70) + '...' : s
})

const turnsText = computed(() => {
  const count = props.agent.history_len || 0
  return $t('turns_label', '{count} turns').replace('{count}', count)
})

function select() {
  store.selectedAgentId = props.agent.agent_id
}
</script>

<style scoped>
.agent-card {
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-lg);
  padding: 16px;
  cursor: pointer;
  transition: all var(--transition);
  animation: fadeIn 0.3s ease;
  display: flex;
  flex-direction: column;
  gap: 10px;
  backdrop-filter: blur(4px);
}
.agent-card:hover {
  background: var(--bg-card-hover);
  border-color: var(--border-accent);
  transform: translateY(-1px);
  box-shadow: var(--shadow-card);
}
.agent-card.selected {
  border-color: var(--accent);
  box-shadow: 0 0 0 1px var(--accent), var(--shadow-card);
}
.agent-card.status-thinking {
  border-color: rgba(245, 158, 11, 0.3);
  box-shadow: 0 0 20px rgba(245, 158, 11, 0.06);
}
.agent-card.status-error {
  border-color: rgba(239, 68, 68, 0.3);
}
.card-top {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}
.card-info {
  flex: 1;
  min-width: 0;
}
.card-name {
  font-size: 15px;
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.card-id {
  font-size: 11px;
  font-family: 'JetBrains Mono', monospace;
  color: var(--text-muted);
  margin-top: 2px;
}
.card-model {
  font-size: 10px;
  font-family: 'JetBrains Mono', monospace;
  color: var(--accent);
  opacity: 0.75;
  margin-top: 2px;
}
.card-badge {
  font-size: 11px;
  font-weight: 600;
  padding: 3px 10px;
  border-radius: 20px;
  white-space: nowrap;
  display: flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}
.card-badge.idle {
  background: rgba(100, 116, 139, 0.12);
  color: var(--text-muted);
}
.card-badge.thinking {
  background: rgba(245, 158, 11, 0.12);
  color: var(--warning);
}
.card-badge.done {
  background: rgba(16, 185, 129, 0.12);
  color: var(--success);
}
.card-badge.error {
  background: rgba(239, 68, 68, 0.12);
  color: var(--danger);
}
.spinner {
  width: 8px;
  height: 8px;
  border: 2px solid transparent;
  border-top-color: currentColor;
  border-radius: 50%;
  animation: spin 0.6s linear infinite;
}
@keyframes spin { to { transform: rotate(360deg); } }
.card-prompt {
  font-size: 12px;
  color: var(--text-secondary);
  line-height: 1.4;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.card-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 11px;
  color: var(--text-muted);
  padding-top: 6px;
  border-top: 1px solid var(--border-subtle);
}
.card-stat {
  display: flex;
  align-items: center;
  gap: 4px;
}
.card-stat.live {
  color: var(--warning);
}
.card-stat.done {
  color: var(--success);
}
.live-dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--warning);
  animation: pulse 1.2s ease-in-out infinite;
}
</style>
