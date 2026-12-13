<template>
  <div class="app-shell">
    <StatusBar />
    <main class="dashboard">
      <div v-if="!hasAgents" class="empty">
        <div class="empty-icon">
          <svg width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.2">
            <circle cx="12" cy="12" r="3"/>
            <path d="M12 1v4M12 19v4M4.22 4.22l2.83 2.83M16.95 16.95l2.83 2.83M1 12h4M19 12h4M4.22 19.78l2.83-2.83M16.95 7.05l2.83-2.83"/>
          </svg>
        </div>
        <h3 v-html="$t('no_agents_title')"></h3>
        <p v-html="$t('no_agents_desc')"></p>
      </div>
      <div v-else class="agent-grid">
        <AgentCard v-for="agent in agentList" :key="agent.agent_id" :agent="agent" />
      </div>
    </main>
    <AgentDrawer v-if="store.selectedAgentId" />
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted } from 'vue'
import { store, socket } from './store.js'
import StatusBar from './components/StatusBar.vue'
import AgentCard from './components/AgentCard.vue'
import AgentDrawer from './components/AgentDrawer.vue'

const hasAgents = computed(() => Object.keys(store.agents).length > 0)
const agentList = computed(() => Object.values(store.agents))

// i18n helper
const _i18n = (typeof window !== 'undefined' && window.CHIYUKI_I18N) || {}
function $t(key, fallback) { return _i18n[key] || fallback || key }

// Provide $t globally
import { provide } from 'vue'
provide('$t', $t)

function setupSocket() {
  socket.on('connect', () => {
    store.connected = true
    socket.emit('get_agents')
  })
  socket.on('disconnect', () => { store.connected = false })
  socket.on('agents:list', (data) => {
    for (const a of data.agents) {
      a.history = a.history || []
      // Snapshot of an in-flight turn, so a refresh mid-run still shows the
      // accumulated thinking / tool calls instead of an empty panel.
      a.tool_calls = a.current_tool_calls || a.tool_calls || []
      store.agents[a.agent_id] = a
    }
  })
  socket.on('agent:created', (data) => {
    data.history = data.history || []
    data.tool_calls = data.current_tool_calls || []
    store.agents[data.agent_id] = data
  })
  socket.on('agent:updated', (data) => {
    const existing = store.agents[data.agent_id]
    if (existing) {
      existing.status = data.status
      if (data.status === 'thinking') {
        // A brand-new turn begins: clear the live buffers that the per-round
        // streaming events accumulate into.
        existing.tool_calls = []
        existing.current_thinking = ''
        existing.current_answer = ''
      }
      if (data.current_thinking !== undefined) existing.current_thinking = data.current_thinking
      if (data.current_answer !== undefined) existing.current_answer = data.current_answer
      if (data.current_tool_calls) existing.tool_calls = data.current_tool_calls
      if (data.history) existing.history = data.history
    }
  })
  socket.on('agent:thinking:start', (data) => {
    const a = store.agents[data.agent_id]
    if (a) {
      // Every model round re-emits this. Keep the buffers so earlier rounds'
      // thinking and tool calls stay on screen; just mark the turn active.
      a.status = 'thinking'
    }
  })
  socket.on('agent:thinking:chunk', (data) => {
    const a = store.agents[data.agent_id]
    if (a) a.current_thinking = (a.current_thinking || '') + data.text
  })
  socket.on('agent:thinking:end', (data) => {
    // Stay marked active: more tool-call rounds may follow this one.
    const a = store.agents[data.agent_id]
    if (a) a.status = 'thinking'
  })
  socket.on('agent:answer:chunk', (data) => {
    const a = store.agents[data.agent_id]
    if (a) a.current_answer = (a.current_answer || '') + data.text
  })
  socket.on('agent:answer:end', (data) => {
    const a = store.agents[data.agent_id]
    if (a) {
      // Do not overwrite the accumulated answer with this round's slice, and
      // stay 'thinking' until the manager emits the final idle update.
      if (!a.current_answer) a.current_answer = data.final_answer || a.current_answer
    }
  })
  socket.on('agent:tool:exec', (data) => {
    const a = store.agents[data.agent_id]
    if (a) {
      if (!a.tool_calls) a.tool_calls = []
      a.tool_calls.push({
        name: data.name,
        arguments: data.arguments,
        status: 'running',
        output: null,
      })
    }
  })
  socket.on('agent:tool:result', (data) => {
    const a = store.agents[data.agent_id]
    if (a && a.tool_calls) {
      // Match the most recent still-running call with this name so parallel
      // / repeated calls in later rounds are resolved correctly.
      let target = null
      for (let i = a.tool_calls.length - 1; i >= 0; i--) {
        const tc = a.tool_calls[i]
        if (tc.status === 'running' && tc.name === data.name) { target = tc; break }
      }
      if (!target) {
        const last = a.tool_calls[a.tool_calls.length - 1]
        if (last && last.name === data.name) target = last
      }
      if (target) {
        target.status = 'done'
        target.output = data.output
      }
    }
  })
  socket.on('agent:history:cleared', (data) => {
    const a = store.agents[data.agent_id]
    if (a) {
      a.history = []
      a.tool_calls = []
    }
  })
}

onMounted(setupSocket)
onUnmounted(() => { socket.removeAllListeners() })
</script>

<style scoped>
.app-shell {
  height: 100%;
  display: flex;
  flex-direction: column;
}
.dashboard {
  flex: 1;
  overflow-y: auto;
  padding: 24px;
}
.empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  height: 100%;
  color: var(--text-muted);
  text-align: center;
  gap: 12px;
}
.empty-icon {
  width: 80px;
  height: 80px;
  border-radius: 50%;
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--accent);
  margin-bottom: 8px;
}
.empty h3 {
  font-size: 18px;
  font-weight: 600;
  color: var(--text-secondary);
}
.empty p {
  font-size: 13px;
  line-height: 1.6;
  max-width: 400px;
}
.empty code {
  background: rgba(20, 184, 166, 0.1);
  padding: 1px 5px;
  border-radius: 3px;
  font-family: 'JetBrains Mono', monospace;
  font-size: 12px;
  color: var(--accent);
}
.agent-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 14px;
}
</style>
