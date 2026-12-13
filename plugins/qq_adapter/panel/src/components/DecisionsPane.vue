<script setup>
import { computed, ref } from 'vue'
import Icon from './Icon.vue'
import { clockTime, fullTime } from '../utils'

const props = defineProps({
  decisions: { type: Array, default: () => [] },
  selectedKey: { type: String, default: '' },
  selectedName: { type: String, default: '' },
  loading: { type: Boolean, default: false },
  error: { type: String, default: '' },
})

const emit = defineEmits(['clear', 'select'])

const onlyCurrent = ref(false)
const expanded = ref(new Set())

const filtered = computed(() => {
  const list = [...props.decisions].reverse()
  if (!onlyCurrent.value || !props.selectedKey) return list
  return list.filter((entry) => entry.key === props.selectedKey)
})

function actionOf(entry) {
  const action = String(entry.action || '').toLowerCase()
  if (action === 'reply') return '回复'
  if (action === 'skip') return '跳过'
  if (entry.error) return '错误'
  return entry.action || '未知'
}

function actionClass(entry) {
  const action = String(entry.action || '').toLowerCase()
  if (action === 'reply') return 'reply'
  if (action === 'skip') return 'skip'
  return 'error'
}

function sourceLabel(entry) {
  const source = String(entry.source || '').toLowerCase()
  if (source === 'llm') return 'LLM'
  if (source === 'rules' || source === 'rule' || source === 'score') return '规则'
  return source ? source.toUpperCase() : ''
}

function scoreLabel(entry) {
  const raw = entry.score
  if (raw === null || raw === undefined || raw === '') return null
  const score = Number(raw)
  return Number.isFinite(score) ? Math.round(score) : null
}

function scorePercent(entry) {
  const score = scoreLabel(entry)
  if (score === null) return 0
  return Math.max(0, Math.min(100, score))
}

function isExpanded(entry) {
  return expanded.value.has(entry)
}

function toggle(entry) {
  if (expanded.value.has(entry)) {
    expanded.value.delete(entry)
  } else {
    expanded.value.add(entry)
  }
}
</script>

<template>
  <section class="pane">
    <div class="pane-head">
      <div>
        <h2 class="pane-title">Planner 决策</h2>
        <p class="pane-sub">每批消息的评分、判定和原因，最近 {{ decisions.length }} 条</p>
      </div>
      <div class="pane-actions">
        <label class="checkbox" v-if="selectedKey">
          <input type="checkbox" v-model="onlyCurrent" />
          只看 {{ selectedName || '当前会话' }}
        </label>
        <button class="btn ghost" type="button" @click="emit('clear')">
          <Icon name="trash" :size="14" />
          清空
        </button>
      </div>
    </div>

    <div class="pane-scroll decision-list">
      <p v-if="error" class="empty error">{{ error }}</p>
      <p v-else-if="loading && !decisions.length" class="empty">加载中…</p>
      <p v-else-if="!filtered.length" class="empty">
        还没有决策记录，收到消息后这里会显示评分与原因
      </p>

      <article
        v-for="(entry, index) in filtered"
        :key="`${entry.time}-${index}`"
        class="decision"
        :class="actionClass(entry)"
      >
        <header class="decision-head">
          <button
            class="decision-chat"
            type="button"
            @click="emit('select', entry.key)"
            :title="entry.key"
          >
            {{ entry.name || entry.key }}
          </button>
          <span class="kind-chip">{{ entry.kind === 'group' ? '群' : '私' }}</span>
          <span class="chip tiny" :class="actionClass(entry)">{{ actionOf(entry) }}</span>
          <span v-if="sourceLabel(entry)" class="chip tiny ghost">{{ sourceLabel(entry) }}</span>
          <time class="decision-time" :title="fullTime(entry.time)">{{
            clockTime(entry.time)
          }}</time>
        </header>

        <div class="score-wrap" v-if="scoreLabel(entry) !== null">
          <div class="score-track">
            <div class="score-fill" :style="{ width: `${scorePercent(entry)}%` }"></div>
          </div>
          <span class="score-num">{{ scoreLabel(entry) }}</span>
          <span v-if="entry.threshold !== null && entry.threshold !== undefined" class="score-th"
            >/ {{ entry.threshold }}</span
          >
        </div>

        <p class="decision-preview" v-if="entry.preview" @click="toggle(entry)">
          {{ entry.preview }}
        </p>
        <p class="decision-reason" v-if="entry.reason" @click="toggle(entry)">
          <strong>原因：</strong>{{ entry.reason }}
        </p>
        <p class="decision-detail" v-if="isExpanded(entry) && entry.detail">
          <strong>计划：</strong>{{ entry.detail }}
        </p>
        <p class="decision-error" v-if="entry.error">
          <strong>错误：</strong>{{ entry.error }}
        </p>
      </article>
    </div>
  </section>
</template>
