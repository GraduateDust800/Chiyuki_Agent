<template>
  <div class="drawer-overlay" @click.self="close">
    <aside class="drawer">
      <header class="drawer-header">
        <div>
          <div class="drawer-title">{{ agent.name }}</div>
          <div class="drawer-id">{{ agent.agent_id }}</div>
          <div v-if="agent.model" class="drawer-model">
            {{ agent.model }}<span v-if="agent.vision_capable"> · vision</span>
          </div>
        </div>
        <div class="drawer-actions">
          <button class="btn-clear" @click="clearHistory" :title="$t('btn_clear_history')">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
              <polyline points="3 6 5 6 21 6"/>
              <path d="M19 6v14a2 2 0 01-2 2H7a2 2 0 01-2-2V6m3 0V4a2 2 0 012-2h4a2 2 0 012 2v2"/>
            </svg>
          </button>
          <button class="btn-close" @click="close" :title="$t('btn_close')">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
              <line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>
            </svg>
          </button>
        </div>
      </header>

      <div class="drawer-system">
        <div class="section-label">{{ $t('system_prompt_label', 'System Prompt') }}</div>
        <div class="system-prompt">{{ agent.system_prompt }}</div>
      </div>

      <div class="drawer-timeline" ref="timelineRef">
        <div v-if="!agent.history || agent.history.length === 0" class="empty-timeline">
          {{ $t('no_history', 'No conversation history yet') }}
        </div>
        <template v-for="(msg, i) in agent.history" :key="i">
          <div v-if="msg.role === 'user'" class="timeline-item user-item">
            <div class="timeline-marker user-marker">U</div>
            <div class="timeline-content">
              <div class="timeline-label">{{ $t('task_label', 'Task') }}</div>
              <div class="timeline-text">{{ msg.content }}</div>
            </div>
          </div>
          <div v-else class="timeline-item agent-item">
            <div class="timeline-marker agent-marker">{{ nameInitial }}</div>
            <div class="timeline-content">
              <div class="timeline-label">{{ $t('response_label', 'Response') }}</div>
              <div class="timeline-text response-text" v-html="renderMarkdown(msg.content)"></div>
            </div>
          </div>
        </template>

        <div v-if="isThinking" class="timeline-item thinking-item">
          <div class="timeline-marker thinking-marker">
            <span class="mini-spinner"></span>
          </div>
          <div class="timeline-content">
            <div class="timeline-label thinking-label">{{ $t('thinking_label', 'Thinking') }}</div>
            <div class="thinking-box" ref="thinkingRef">{{ storedThinking }}</div>
          </div>
        </div>

        <div v-for="(tc, i) in toolCalls" :key="'tc-'+i" class="timeline-item tool-item">
          <div class="timeline-marker tool-marker">
            <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
              <path d="M14.7 6.3a1 1 0 000 1.4l1.6 1.6a1 1 0 001.4 0l3.77-3.77a6 6 0 01-7.94 7.94l-6.91 6.91a2.12 2.12 0 01-3-3l6.91-6.91a6 6 0 017.94-7.94l-3.76 3.76z"/>
            </svg>
          </div>
          <div class="timeline-content">
            <div class="timeline-label">
              <span class="tool-name">{{ tc.name }}</span>
              <span :class="'tool-status ' + tc.status">{{ tc.status === 'running' ? 'Running...' : 'Done' }}</span>
            </div>
            <div v-if="tc.arguments" class="tool-details" :class="{ expanded: _toolExpanded[i] }">
              <button class="tool-toggle" @click="_toggleTool(i)">
                <span class="tool-arrow">{{ _toolExpanded[i] ? '▼' : '▶' }}</span>
                {{ _toolExpanded[i] ? 'Hide' : 'Show details' }}
              </button>
              <div v-if="_toolExpanded[i]" class="tool-payload">
                <div class="tool-section-label">Arguments</div>
                <pre class="tool-json">{{ JSON.stringify(tc.arguments, null, 2) }}</pre>
                <div v-if="tc.output" class="tool-section-label" style="margin-top:8px">Result</div>
                <pre v-if="tc.output" class="tool-json">{{ tc.output.length > 3000 ? tc.output.slice(0, 3000) + '\n... (truncated)' : tc.output }}</pre>
              </div>
            </div>
          </div>
        </div>

        <div v-if="storedAnswer && isThinking" class="timeline-item agent-item">
          <div class="timeline-marker agent-marker">{{ nameInitial }}</div>
          <div class="timeline-content">
            <div class="timeline-label">{{ $t('streaming_label', 'Streaming...') }}</div>
            <div class="timeline-text response-text" v-html="renderMarkdown(storedAnswer)"></div>
          </div>
        </div>
      </div>
    </aside>
  </div>
</template>

<script setup>
import { computed, ref, watch, nextTick } from 'vue'
import { marked } from 'marked'
import { store } from '../store.js'
import { useT } from './useI18n.js'

const { $t } = useT()

const timelineRef = ref(null)
const thinkingRef = ref(null)
const storedThinking = ref('')
const storedAnswer = ref('')
const _toolExpanded = ref({})

const toolCalls = computed(() => {
  if (!agent.value?.tool_calls) return []
  return agent.value.tool_calls
})

function _toggleTool(i) {
  _toolExpanded.value[i] = !_toolExpanded.value[i]
}

const agent = computed(() => store.agents[store.selectedAgentId])

const nameInitial = computed(() => {
  return agent.value ? agent.value.name.charAt(0).toUpperCase() : 'A'
})

const isThinking = computed(() => agent.value?.status === 'thinking')

function renderMarkdown(text) {
  if (!text) return ''
  try {
    return marked.parse(text, { breaks: true })
  } catch {
    return text
  }
}

function close() {
  store.selectedAgentId = null
  storedThinking.value = ''
  storedAnswer.value = ''
  _toolExpanded.value = {}
}

function clearHistory() {
  const sid = store.selectedAgentId
  if (sid) {
    socket.emit('clear_agent_history', { agent_id: sid })
  }
}

import { socket } from '../store.js'

watch(() => agent.value?.current_thinking, (val) => {
  if (val) storedThinking.value = val
  nextTick(() => { if (thinkingRef.value) thinkingRef.value.scrollTop = thinkingRef.value.scrollHeight })
})

watch(() => agent.value?.current_answer, (val) => {
  if (val) storedAnswer.value = val
  nextTick(scrollDown)
})

watch(() => agent.value?.history?.length, () => {
  nextTick(scrollDown)
})

watch(() => agent.value?.status, (s) => {
  if (s === 'idle' || s === 'done') {
    storedAnswer.value = ''
    storedThinking.value = ''
  }
})

function scrollDown() {
  nextTick(() => {
    if (timelineRef.value) {
      timelineRef.value.scrollTop = timelineRef.value.scrollHeight
    }
  })
}
</script>

<style scoped>
.drawer-overlay {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.5);
  z-index: 100;
  display: flex;
  justify-content: flex-end;
  animation: fadeIn 0.15s ease;
}
.drawer {
  width: 480px;
  max-width: 90vw;
  height: 100%;
  background: var(--bg-surface);
  border-left: 1px solid var(--border-subtle);
  display: flex;
  flex-direction: column;
  animation: slideIn 0.2s ease;
  box-shadow: -8px 0 30px rgba(0, 0, 0, 0.4);
}
.drawer-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  padding: 16px 20px;
  border-bottom: 1px solid var(--border-subtle);
  flex-shrink: 0;
}
.drawer-title {
  font-size: 16px;
  font-weight: 600;
}
.drawer-id {
  font-size: 11px;
  font-family: 'JetBrains Mono', monospace;
  color: var(--text-muted);
  margin-top: 2px;
}
.drawer-model {
  font-size: 10px;
  font-family: 'JetBrains Mono', monospace;
  color: var(--accent);
  opacity: 0.8;
  margin-top: 2px;
}
.drawer-actions {
  display: flex;
  gap: 6px;
}
.btn-clear, .btn-close {
  width: 30px;
  height: 30px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-subtle);
  background: transparent;
  color: var(--text-muted);
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  transition: all var(--transition);
}
.btn-clear:hover {
  color: var(--danger);
  border-color: rgba(239, 68, 68, 0.3);
  background: rgba(239, 68, 68, 0.06);
}
.btn-close:hover {
  color: var(--text-primary);
  border-color: var(--border-accent);
}
.drawer-system {
  padding: 12px 20px;
  border-bottom: 1px solid var(--border-subtle);
  flex-shrink: 0;
}
.section-label {
  font-size: 10px;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: var(--text-muted);
  margin-bottom: 6px;
}
.system-prompt {
  font-size: 12px;
  color: var(--text-secondary);
  line-height: 1.5;
  max-height: 60px;
  overflow-y: auto;
}
.drawer-timeline {
  flex: 1;
  overflow-y: auto;
  padding: 16px 20px;
}
.empty-timeline {
  text-align: center;
  color: var(--text-muted);
  font-size: 13px;
  padding: 40px 0;
}
.timeline-item {
  display: flex;
  gap: 10px;
  margin-bottom: 14px;
  animation: fadeIn 0.25s ease;
}
.timeline-marker {
  width: 24px;
  height: 24px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 10px;
  font-weight: 700;
  flex-shrink: 0;
  margin-top: 2px;
}
.user-marker {
  background: rgba(20, 184, 166, 0.15);
  color: var(--accent);
}
.agent-marker {
  background: rgba(139, 92, 246, 0.15);
  color: #a78bfa;
}
.thinking-marker {
  background: rgba(245, 158, 11, 0.12);
}
.timeline-content {
  flex: 1;
  min-width: 0;
}
.timeline-label {
  font-size: 10px;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--text-muted);
  margin-bottom: 4px;
}
.thinking-label {
  color: var(--warning);
}
.timeline-text {
  font-size: 13px;
  line-height: 1.5;
  color: var(--text-primary);
  white-space: pre-wrap;
  word-break: break-word;
}
.response-text {
  color: var(--text-primary);
}
.response-text :deep(p) { margin-bottom: 6px; }
.response-text :deep(p:last-child) { margin-bottom: 0; }
.response-text :deep(code) {
  background: rgba(139, 92, 246, 0.1);
  padding: 1px 5px;
  border-radius: 3px;
  font-size: 12px;
  font-family: 'JetBrains Mono', monospace;
}
.response-text :deep(pre) {
  background: rgba(0,0,0,0.3);
  padding: 10px 12px;
  border-radius: var(--radius-sm);
  overflow-x: auto;
  margin: 6px 0;
}
.response-text :deep(pre code) {
  background: transparent;
  padding: 0;
  font-size: 12px;
}
.thinking-box {
  background: rgba(0, 0, 0, 0.35);
  border: 1px solid rgba(16, 185, 129, 0.1);
  border-radius: var(--radius-sm);
  padding: 10px 12px;
  font-family: 'JetBrains Mono', monospace;
  font-size: 11px;
  line-height: 1.5;
  color: #6ee7b7;
  max-height: 300px;
  overflow-y: auto;
  white-space: pre-wrap;
  word-break: break-word;
}
.mini-spinner {
  width: 10px;
  height: 10px;
  border: 2px solid rgba(245, 158, 11, 0.2);
  border-top-color: var(--warning);
  border-radius: 50%;
  animation: spin 0.6s linear infinite;
}
@keyframes spin { to { transform: rotate(360deg); } }

.tool-item {
  animation: fadeIn 0.25s ease;
  margin-bottom: 10px;
}
.tool-marker {
  background: rgba(99, 102, 241, 0.12);
  color: var(--accent);
  display: flex;
  align-items: center;
  justify-content: center;
}
.tool-status {
  font-size: 10px;
  margin-left: 6px;
  font-weight: 500;
}
.tool-status.running { color: var(--warning); }
.tool-status.done { color: var(--success); }
.tool-name {
  font-family: 'JetBrains Mono', monospace;
  font-size: 11px;
  color: var(--accent);
  font-weight: 500;
}
.tool-toggle {
  background: none;
  border: none;
  color: var(--text-muted);
  font-size: 11px;
  cursor: pointer;
  padding: 4px 0;
  font-family: inherit;
  display: flex;
  align-items: center;
  gap: 4px;
  margin-top: 4px;
}
.tool-toggle:hover { color: var(--text-secondary); }
.tool-arrow { font-size: 8px; }
.tool-payload {
  margin-top: 8px;
  padding: 10px;
  background: rgba(0, 0, 0, 0.3);
  border-radius: var(--radius-sm);
  border: 1px solid rgba(99, 102, 241, 0.15);
}
.tool-section-label {
  font-size: 10px;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--text-muted);
  margin-bottom: 6px;
  font-weight: 600;
}
.tool-json {
  font-family: 'JetBrains Mono', monospace;
  font-size: 11px;
  line-height: 1.5;
  color: var(--text-secondary);
  white-space: pre-wrap;
  word-break: break-all;
  max-height: 250px;
  overflow-y: auto;
  margin: 0;
  padding: 8px;
  background: rgba(0, 0, 0, 0.2);
  border-radius: 4px;
}
</style>
