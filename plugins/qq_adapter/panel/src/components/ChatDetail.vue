<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import Avatar from './Avatar.vue'
import Icon from './Icon.vue'
import MessageItem from './MessageItem.vue'
import { clockTime, chatTime, toast } from '../utils'

const props = defineProps({
  chat: { type: Object, default: null },
  loading: { type: Boolean, default: false },
  error: { type: String, default: '' },
  showIds: { type: Boolean, default: true },
  selfId: { type: String, default: '' },
  selfName: { type: String, default: '千雪' },
  planner: { type: Object, default: () => ({}) },
  decisions: { type: Array, default: () => [] },
})

const emit = defineEmits(['back', 'refresh', 'delete', 'image', 'toggle-ids'])

const scroller = ref(null)
const plannerOpen = ref(false)
let stick = true

const messages = computed(() => props.chat?.messages || [])

const lastDecision = computed(() => {
  const list = props.decisions || []
  return list.length ? list[list.length - 1] : null
})

const plannerScore = computed(() => {
  const entry = lastDecision.value
  if (!entry) return null
  const raw = entry.score
  if (raw === null || raw === undefined || raw === '') return null
  const score = Number(raw)
  return Number.isFinite(score) ? Math.round(score) : null
})

function decisionAction(entry) {
  if (!entry) return ''
  const action = String(entry.action || entry.decision || '').toLowerCase()
  if (action.includes('reply') || action === '回复') return '回复'
  if (action.includes('skip') || action === '跳过') return '跳过'
  if (entry.error) return '错误'
  return entry.action || '未知'
}

function decisionClass(entry) {
  const action = decisionAction(entry)
  if (action === '回复') return 'reply'
  if (action === '跳过') return 'skip'
  return 'error'
}

function atBottom() {
  const el = scroller.value
  if (!el) return true
  return el.scrollHeight - el.scrollTop - el.clientHeight < 140
}

function onScroll() {
  stick = atBottom()
}

function scrollToBottom(smooth = false) {
  const el = scroller.value
  if (!el) return
  el.scrollTo({ top: el.scrollHeight, behavior: smooth ? 'smooth' : 'auto' })
}

watch(
  () => props.chat?.key,
  async (key, previous) => {
    if (!key || key === previous) return
    stick = true
    plannerOpen.value = false
    await nextTick()
    scrollToBottom(false)
    // Images load after the first paint and grow the transcript; keep the
    // newest message in view once they have settled.
    window.setTimeout(() => {
      if (stick) scrollToBottom(false)
    }, 600)
  }
)

watch(
  () => props.chat?.messages?.length || 0,
  async (count, previous) => {
    if (!count || count <= (previous || 0)) return
    const wasStick = stick
    await nextTick()
    if (wasStick) scrollToBottom(true)
  }
)

function findMessageElement(target) {
  const root = scroller.value
  if (!root) return null
  const ids = [target?.id, target?.mid].filter(Boolean).map(String)
  for (const id of ids) {
    const safe = id.replace(/["\\]/g, '\\$&')
    const byQq = root.querySelector(`[data-qqid="${safe}"]`)
    if (byQq) return byQq
    const byMid = root.querySelector(`[data-mid="${safe}"]`)
    if (byMid) return byMid
  }
  return null
}

async function jumpTo(target) {
  if (!target || !(target.id || target.mid)) return
  const found = findMessageElement(target)
  if (!found) {
    toast('引用的消息不在当前记录中', 'info')
    return
  }
  found.scrollIntoView({ behavior: 'smooth', block: 'center' })
  found.classList.add('flash')
  window.setTimeout(() => found.classList.remove('flash'), 1800)
}
</script>

<template>
  <section class="chat-detail">
    <template v-if="chat">
      <header class="chat-head">
        <button
          class="icon-btn back-btn"
          type="button"
          title="返回会话列表"
          @click="emit('back')"
        >
          <Icon name="back" :size="18" />
        </button>
        <Avatar
          :name="chat.name"
          :id="chat.target_id"
          :kind="chat.kind === 'group' ? 'group' : 'user'"
          :size="42"
        />
        <div class="chat-head-main">
          <div class="chat-head-title">
            {{ chat.name }}
            <span class="kind-chip">{{ chat.kind === 'group' ? '群聊' : '私聊' }}</span>
          </div>
          <div class="chat-head-sub">
            <span class="mono sub-key">{{ chat.key }}</span>
            <span class="sep key-sep">·</span>
            <span>{{ chat.message_count || 0 }} 条消息</span>
            <span class="sep" v-if="decisions.length">·</span>
            <span v-if="decisions.length">{{ decisions.length }} 次决策</span>
            <span class="sep" v-if="chat.updated_at">·</span>
            <span v-if="chat.updated_at">{{ chatTime(chat.updated_at) }}</span>
          </div>
        </div>
        <div class="chat-head-actions">
          <button
            class="icon-btn"
            type="button"
            :class="{ on: showIds }"
            :title="showIds ? '隐藏消息 ID' : '显示消息 ID'"
            @click="emit('toggle-ids')"
          >
            <Icon name="copy" :size="16" />
          </button>
          <button class="icon-btn" type="button" title="刷新会话" @click="emit('refresh')">
            <Icon name="refresh" :size="16" />
          </button>
          <button
            class="icon-btn danger"
            type="button"
            title="删除会话记录"
            @click="emit('delete', chat)"
          >
            <Icon name="trash" :size="16" />
          </button>
        </div>
      </header>

      <div class="planner-bar" :class="{ open: plannerOpen }">
        <button type="button" class="planner-toggle" @click="plannerOpen = !plannerOpen">
          <span class="planner-icon">🧠</span>
          <template v-if="lastDecision">
            <span class="planner-title">最近决策</span>
            <span class="planner-score" :class="decisionClass(lastDecision)">{{
              plannerScore === null ? '未评分' : `${plannerScore} 分`
            }}</span>
            <span class="chip tiny" :class="decisionClass(lastDecision)">
              {{ decisionAction(lastDecision) }}
            </span>
            <span class="planner-time">{{ clockTime(lastDecision.time) }}</span>
          </template>
          <template v-else>
            <span class="planner-title">只读模式</span>
            <span class="planner-meta">是否回复由 Planner 自动决策</span>
          </template>
          <span class="planner-caret">{{ plannerOpen ? '▴' : '▾' }}</span>
        </button>
        <div v-if="plannerOpen" class="planner-detail">
          <div class="planner-detail-text">
            <p v-if="lastDecision?.reason">
              <strong>原因：</strong>{{ lastDecision.reason }}
            </p>
            <p v-if="lastDecision?.preview">
              <strong>消息：</strong>{{ lastDecision.preview }}
            </p>
            <p v-if="lastDecision?.error" class="danger-text">
              <strong>错误：</strong>{{ lastDecision.error }}
            </p>
            <p v-if="!lastDecision">
              还没有决策记录，收到消息后这里会显示评分与原因。
            </p>
          </div>
          <div class="planner-config">
            <span class="chip tiny">
              评分阈值 {{ planner.threshold ?? '—' }}
            </span>
            <span class="chip tiny" :class="{ on: planner.score_enabled }">
              规则评分 {{ planner.score_enabled ? '开' : '关' }}
            </span>
            <span class="chip tiny" :class="{ on: planner.llm_enabled }">
              LLM 决策 {{ planner.llm_enabled ? '开' : '关' }}
            </span>
            <span class="chip tiny" :class="{ on: planner.wait_enabled }">
              等待 {{ planner.wait_enabled ? '开' : '关' }}
            </span>
          </div>
        </div>
      </div>

      <div class="transcript" ref="scroller" @scroll.passive="onScroll">
        <div v-if="error" class="empty big error">{{ error }}</div>
        <div v-else-if="loading && !messages.length" class="empty big">加载中…</div>
        <div v-else-if="!messages.length" class="empty big">暂无消息记录</div>
        <MessageItem
          v-for="(msg, index) in messages"
          :key="msg.mid || `${msg.time}-${index}`"
          :msg="msg"
          :prev="index ? messages[index - 1] : null"
          :show-ids="showIds"
          :self-id="selfId"
          :self-name="selfName"
          @image="(src) => emit('image', src)"
          @jump="jumpTo"
        />
      </div>

      <footer class="transcript-foot">
        <span class="foot-readonly">只读模式 · 是否回复由 Planner 自动决策</span>
        <span class="foot-stats">
          <span class="chip tiny">{{ messages.length }} 条记录</span>
          <button class="chip tiny link" type="button" @click="emit('toggle-ids')">
            {{ showIds ? '隐藏 ID' : '显示 ID' }}
          </button>
        </span>
      </footer>
    </template>

    <div v-else class="empty big">
      <template v-if="loading">加载中…</template>
      <template v-else>选择左侧的群聊或私聊查看记录</template>
    </div>
  </section>
</template>
