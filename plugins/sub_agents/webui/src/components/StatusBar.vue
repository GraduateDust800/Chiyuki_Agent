<template>
  <header class="status-bar">
    <div class="bar-left">
      <span class="brand">
        <svg class="brand-icon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <circle cx="12" cy="12" r="3"/>
          <path d="M12 1v4M12 19v4M4.22 4.22l2.83 2.83M16.95 16.95l2.83 2.83M1 12h4M19 12h4M4.22 19.78l2.83-2.83M16.95 7.05l2.83-2.83"/>
        </svg>
        {{ $t('brand_name', 'Sub-Agents') }}
      </span>
      <span class="divider">|</span>
      <span class="stat">
        <span class="stat-num">{{ agentCount }}</span>
        <span class="stat-label">{{ $t('agents_count', 'agents') }}</span>
      </span>
      <span v-if="activeCount > 0" class="stat active">
        <span class="stat-num">{{ activeCount }}</span>
        <span class="stat-label">{{ $t('active_count', 'active') }}</span>
      </span>
    </div>
    <div class="bar-right">
      <span class="conn-status" :class="{ connected: store.connected }">
        <span class="conn-dot"></span>
        {{ store.connected ? $t('connected', 'Connected') : $t('disconnected', 'Disconnected') }}
      </span>
    </div>
  </header>
</template>

<script setup>
import { computed } from 'vue'
import { store } from '../store.js'
import { useT } from './useI18n.js'

const { $t } = useT()

const agentCount = computed(() => Object.keys(store.agents).length)
const activeCount = computed(() => {
  return Object.values(store.agents).filter(a => a.status === 'thinking').length
})
</script>

<style scoped>
.status-bar {
  height: 48px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 20px;
  background: rgba(3, 7, 18, 0.9);
  border-bottom: 1px solid var(--border-subtle);
  flex-shrink: 0;
  backdrop-filter: blur(8px);
}
.bar-left {
  display: flex;
  align-items: center;
  gap: 14px;
}
.brand {
  font-size: 15px;
  font-weight: 700;
  color: var(--accent);
  display: flex;
  align-items: center;
  gap: 8px;
}
.brand-icon {
  opacity: 0.8;
}
.divider {
  color: var(--border-accent);
  font-size: 14px;
  opacity: 0.4;
}
.stat {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  color: var(--text-muted);
}
.stat.active .stat-num {
  color: var(--warning);
}
.stat-num {
  font-weight: 600;
  font-size: 13px;
  color: var(--text-secondary);
  font-variant-numeric: tabular-nums;
}
.stat-label {
  text-transform: uppercase;
  letter-spacing: 0.04em;
  font-size: 11px;
}
.bar-right {
  display: flex;
  align-items: center;
  gap: 12px;
}
.conn-status {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  color: var(--text-muted);
  text-transform: uppercase;
  letter-spacing: 0.04em;
}
.conn-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--danger);
}
.conn-status.connected .conn-dot {
  background: var(--success);
  box-shadow: 0 0 6px rgba(16, 185, 129, 0.5);
}
</style>
