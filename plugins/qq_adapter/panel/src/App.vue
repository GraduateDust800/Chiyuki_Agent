<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { api } from './api'
import { toast } from './utils'
import Icon from './components/Icon.vue'
import ChatList from './components/ChatList.vue'
import ChatDetail from './components/ChatDetail.vue'
import DecisionsPane from './components/DecisionsPane.vue'
import TogglePane from './components/TogglePane.vue'
import Lightbox from './components/Lightbox.vue'
import ConfirmDialog from './components/ConfirmDialog.vue'
import ToastHost from './components/ToastHost.vue'
import CompanionPane from './components/CompanionPane.vue'

/* ------------------------------------------------------------------- state */

const TABS = [
  { id: 'chats', label: '会话', icon: 'chat' },
  { id: 'decisions', label: '决策', icon: 'chart' },
  { id: 'tools', label: '工具', icon: 'tune' },
  { id: 'companion', label: '陪伴', icon: 'moon' },
  { id: 'plugins', label: '插件', icon: 'grid' },
]

const tab = ref(localStorage.getItem('qq-panel-tab') || 'chats')
const mobileView = ref('list')

const status = ref({})
const chats = ref([])
const chat = ref(null)
const decisions = ref([])
const tools = ref([])
const plugins = ref([])

const selectedKey = ref(localStorage.getItem('qq-panel-key') || '')
const showIds = ref(localStorage.getItem('qq-panel-show-ids') !== '0')
const theme = ref(localStorage.getItem('qq-panel-theme') || 'system')

const lightboxSrc = ref('')

const loading = reactive({
  chats: false,
  chat: false,
  decisions: false,
  tools: false,
  plugins: false,
})

const errors = reactive({
  chats: '',
  chat: '',
  decisions: '',
  tools: '',
  plugins: '',
})

const confirmState = reactive({
  open: false,
  title: '',
  message: '',
  confirmText: '确定',
  danger: false,
  action: null,
})

/* ----------------------------------------------------------------- derive */

const connected = computed(() => Boolean(status.value?.connected))
const selfId = computed(() => {
  const ids = status.value?.self_ids || []
  return ids.length ? String(ids[0]) : ''
})
const implLabel = computed(
  () => status.value?.implementation_label || status.value?.implementation || ''
)
const selectedChatMeta = computed(() =>
  chats.value.find((item) => item.key === selectedKey.value)
)
const selectedName = computed(
  () => chat.value?.name || selectedChatMeta.value?.name || ''
)
const pageTitle = computed(
  () => TABS.find((item) => item.id === tab.value)?.label || '会话'
)
const pageSubtitle = computed(() => {
  switch (tab.value) {
    case 'decisions':
      return 'Planner 评分与判定原因'
    case 'tools':
      return 'QQ 工具开关（立即生效）'
    case 'companion':
      return '作息、主动陪伴与问候模板'
    case 'plugins':
      return '全局插件启用状态'
    default:
      return selectedName.value
        ? `${selectedName.value} · ${chat.value?.message_count ?? 0} 条消息`
        : '实时会话与决策面板'
  }
})
const mobileClass = computed(() => (mobileView.value === 'detail' ? 'detail' : 'list'))
const themeIcon = computed(() =>
  theme.value === 'light' ? 'sun' : theme.value === 'dark' ? 'moon' : 'auto'
)
const themeLabel = computed(
  () => ({ system: '跟随系统', light: '浅色', dark: '深色' }[theme.value] || '主题')
)

/* ------------------------------------------------------------------ theme */

const mediaQuery = window.matchMedia('(prefers-color-scheme: dark)')

function applyTheme() {
  const dark =
    theme.value === 'dark' || (theme.value === 'system' && mediaQuery.matches)
  document.documentElement.setAttribute('data-theme', dark ? 'dark' : 'light')
  document.documentElement.style.colorScheme = dark ? 'dark' : 'light'
  const meta = document.querySelector('meta[name="theme-color"]')
  if (meta) meta.setAttribute('content', dark ? '#080a0f' : '#f2f4fa')
}

function cycleTheme() {
  const order = ['system', 'light', 'dark']
  const next = order[(order.indexOf(theme.value) + 1) % order.length]
  theme.value = next
  localStorage.setItem('qq-panel-theme', next)
  applyTheme()
  toast(`主题：${themeLabel.value}`)
}

mediaQuery.addEventListener?.('change', applyTheme)

/* ------------------------------------------------------------------ loads */

let chatToken = 0

async function loadStatus(silent = true) {
  try {
    const data = await api.status()
    status.value = data.status || {}
  } catch (e) {
    if (!silent) toast(`状态获取失败：${e.message}`, 'error')
  }
}

async function loadChats(silent = false) {
  if (!silent) loading.chats = true
  try {
    const data = await api.chats()
    chats.value = data.chats || []
    errors.chats = ''
    if (selectedKey.value && !chats.value.some((c) => c.key === selectedKey.value)) {
      chat.value = null
      selectedKey.value = ''
    }
  } catch (e) {
    errors.chats = `会话列表加载失败：${e.message}`
  } finally {
    loading.chats = false
  }
}

function chatFingerprint(data) {
  if (!data) return ''
  const decisions = data.decisions || []
  const last = decisions.length ? decisions[decisions.length - 1]?.time || '' : ''
  return `${data.key}|${data.updated_at || ''}|${data.message_count ?? 0}|${decisions.length}|${last}`
}

async function loadChat(key = selectedKey.value, force = false) {
  if (!key) return
  const token = ++chatToken
  const silent = !force && Boolean(chat.value && chat.value.key === key)
  if (!silent) loading.chat = true
  try {
    const data = await api.chat(key)
    if (token !== chatToken) return
    const fingerprint = chatFingerprint(chat.value)
    if (silent && chatFingerprint(data) === fingerprint) {
      errors.chat = ''
      return
    }
    chat.value = data
    errors.chat = ''
  } catch (e) {
    if (token !== chatToken) return
    errors.chat = `会话加载失败：${e.message}`
    if (!silent) toast(errors.chat, 'error')
  } finally {
    if (token === chatToken) loading.chat = false
  }
}

async function loadDecisions(silent = false) {
  if (!silent) loading.decisions = true
  try {
    const data = await api.decisions(200)
    decisions.value = data.decisions || []
    errors.decisions = ''
  } catch (e) {
    errors.decisions = `决策加载失败：${e.message}`
  } finally {
    loading.decisions = false
  }
}

async function loadTools(silent = false) {
  if (!silent) loading.tools = true
  try {
    const data = await api.tools()
    tools.value = data.tools || []
    errors.tools = ''
  } catch (e) {
    errors.tools = `工具加载失败：${e.message}`
  } finally {
    loading.tools = false
  }
}

async function loadPlugins(silent = false) {
  if (!silent) loading.plugins = true
  try {
    const data = await api.plugins()
    plugins.value = data.plugins || []
    errors.plugins = ''
  } catch (e) {
    errors.plugins = `插件加载失败：${e.message}`
  } finally {
    loading.plugins = false
  }
}

/* ---------------------------------------------------------------- actions */

function selectChat(key) {
  if (!key) return
  selectedKey.value = key
  localStorage.setItem('qq-panel-key', key)
  mobileView.value = 'detail'
  if (chat.value?.key !== key) chat.value = null
  loadChat(key, true)
  if (!decisions.value.length) loadDecisions(true)
}

function backToList() {
  mobileView.value = 'list'
}

function toggleIds() {
  showIds.value = !showIds.value
  localStorage.setItem('qq-panel-show-ids', showIds.value ? '1' : '0')
}

function openConfirm(config) {
  confirmState.open = true
  confirmState.title = config.title || '确认操作'
  confirmState.message = config.message || ''
  confirmState.confirmText = config.confirmText || '确定'
  confirmState.danger = Boolean(config.danger)
  confirmState.action = config.action || null
}

function closeConfirm() {
  confirmState.open = false
  confirmState.action = null
  confirmState.busy = false
}

async function runConfirm() {
  const action = confirmState.action
  if (!action) return
  confirmState.busy = true
  try {
    await action()
    closeConfirm()
  } catch (e) {
    toast(e.message || '操作失败', 'error')
  } finally {
    confirmState.busy = false
  }
}

function askDeleteChat(target) {
  if (!target?.key) return
  openConfirm({
    title: '删除会话记录',
    message: `确定删除会话「${target.name || target.key}」的全部聊天记录？此操作不可恢复。`,
    confirmText: '删除',
    danger: true,
    action: async () => {
      await api.deleteChat(target.key)
      toast('会话记录已删除', 'ok')
      if (selectedKey.value === target.key) {
        selectedKey.value = ''
        chat.value = null
        localStorage.removeItem('qq-panel-key')
        mobileView.value = 'list'
      }
      await loadChats(true)
    },
  })
}

function askClearDecisions() {
  openConfirm({
    title: '清空决策记录',
    message: '确定清空全部 Planner 决策记录？此操作不可恢复。',
    confirmText: '清空',
    danger: true,
    action: async () => {
      await api.clearDecisions()
      decisions.value = []
      if (chat.value) chat.value = { ...chat.value, decisions: [] }
      toast('决策记录已清空', 'ok')
    },
  })
}

async function toggleTool(item, enabled) {
  try {
    const data = await api.setTool(item.name, enabled)
    tools.value = data.tools || tools.value
    toast(`${item.name} 已${enabled ? '启用' : '禁用'}`, 'ok')
  } catch (e) {
    toast(e.message || '工具切换失败', 'error')
  }
}

async function togglePlugin(item, enabled) {
  try {
    const data = await api.setPlugin(item.name, enabled)
    plugins.value = data.plugins || plugins.value
    toast(`${item.name} 已${enabled ? '启用' : '禁用'}`, 'ok')
  } catch (e) {
    toast(e.message || '插件切换失败', 'error')
  }
}

function openTab(id) {
  tab.value = id
  localStorage.setItem('qq-panel-tab', id)
  if (window.matchMedia('(max-width: 900px)').matches) {
    // Switching to 会话 without a selected chat should land on the list,
    // not on the empty detail pane.
    mobileView.value = id === 'chats' && !selectedKey.value ? 'list' : 'detail'
  }
  if (id === 'decisions' && !decisions.value.length) loadDecisions()
  if (id === 'tools' && !tools.value.length) loadTools()
  if (id === 'plugins' && !plugins.value.length) loadPlugins()
}

function openFromDecision(key) {
  openTab('chats')
  selectChat(key)
}

function refreshCurrent() {
  if (tab.value === 'chats') {
    loadChats(true)
    loadStatus(true)
    if (selectedKey.value) loadChat(selectedKey.value, true)
  } else if (tab.value === 'decisions') {
    loadDecisions()
  } else if (tab.value === 'tools') {
    loadTools()
  } else {
    loadPlugins()
  }
  toast('已刷新', 'ok', 1200)
}

/* --------------------------------------------------------------- lifecycle */

let listTimer = null
let chatTimer = null
let statusTimer = null
let auxTimer = null

function pollChat() {
  if (document.hidden || tab.value !== 'chats' || !selectedKey.value) return
  loadChat(selectedKey.value, false)
}

function pollList() {
  if (document.hidden) return
  loadStatus(true)
  if (tab.value === 'chats') loadChats(true)
}

function pollAux() {
  if (document.hidden) return
  if (tab.value === 'decisions') loadDecisions(true)
  if (tab.value === 'tools') loadTools(true)
  if (tab.value === 'plugins') loadPlugins(true)
}

function onVisibility() {
  if (!document.hidden) {
    loadStatus(true)
    if (tab.value === 'chats') {
      loadChats(true)
      pollChat()
    } else if (tab.value === 'decisions') {
      loadDecisions(true)
    }
  }
}

onMounted(async () => {
  applyTheme()
  document.addEventListener('visibilitychange', onVisibility)
  await Promise.all([loadStatus(), loadChats()])
  if (selectedKey.value) {
    mobileView.value = 'list'
    await loadChat(selectedKey.value, true)
  }
  listTimer = window.setInterval(pollList, 8000)
  chatTimer = window.setInterval(pollChat, 4000)
  auxTimer = window.setInterval(pollAux, 8000)
})

onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', onVisibility)
  window.clearInterval(listTimer)
  window.clearInterval(chatTimer)
  window.clearInterval(auxTimer)
  mediaQuery.removeEventListener?.('change', applyTheme)
})

watch(theme, applyTheme)

watch(
  () => tab.value,
  (value) => {
    if (value !== 'chats') mobileView.value = 'detail'
  }
)

watch(showIds, () => localStorage.setItem('qq-panel-show-ids', showIds.value ? '1' : '0'))
</script>

<template>
  <div class="app" :data-tab="tab" :data-view="mobileClass">
    <aside class="rail">
      <div class="rail-logo" title="千雪 · QQ 控制台">
        <svg width="22" height="22" viewBox="0 0 32 32" aria-hidden="true">
          <defs>
            <linearGradient id="railGrad" x1="0" y1="0" x2="1" y2="1">
              <stop offset="0" stop-color="#7c8cff" />
              <stop offset="1" stop-color="#22d3ee" />
            </linearGradient>
          </defs>
          <path
            d="M16 3l2.6 7.7a3 3 0 0 0 1.9 1.9L28 15l-7.5 2.4a3 3 0 0 0-1.9 1.9L16 27l-2.6-7.7a3 3 0 0 0-1.9-1.9L4 15l7.5-2.4a3 3 0 0 0 1.9-1.9z"
            fill="url(#railGrad)"
          />
        </svg>
      </div>

      <nav class="rail-tabs" aria-label="主导航">
        <button
          v-for="item in TABS"
          :key="item.id"
          class="rail-btn"
          type="button"
          :class="{ active: tab === item.id }"
          :title="item.label"
          :aria-current="tab === item.id ? 'page' : undefined"
          @click="openTab(item.id)"
        >
          <Icon :name="item.icon" :size="19" />
          <span class="rail-label">{{ item.label }}</span>
          <span
            v-if="item.id === 'chats' && chats.length"
            class="rail-badge"
            >{{ chats.length }}</span
          >
        </button>
      </nav>

      <div class="rail-foot">
        <span
          class="conn-dot"
          :class="{ on: connected }"
          :title="connected ? `已连接 ${implLabel}` : '未连接'"
        ></span>
        <span class="rail-foot-label">{{ connected ? '在线' : '离线' }}</span>
      </div>
    </aside>

    <div class="main">
      <header class="topbar">
        <div class="brand">
          <div class="brand-text">
            <h1 class="brand-title">
              千雪 · QQ 控制台
              <span class="pane-chip">{{ pageTitle }}</span>
            </h1>
            <p class="brand-sub">{{ pageSubtitle }}</p>
          </div>
        </div>

        <div class="topbar-right">
          <span class="conn-chip" :class="{ on: connected }">
            <span class="conn-dot" :class="{ on: connected }"></span>
            {{ connected ? '已连接' : '未连接' }}
            <span v-if="implLabel" class="impl">{{ implLabel }}</span>
          </span>
          <button
            class="icon-btn"
            type="button"
            :title="`主题：${themeLabel}`"
            @click="cycleTheme"
          >
            <Icon :name="themeIcon" :size="17" />
          </button>
          <button class="icon-btn" type="button" title="刷新当前页面" @click="refreshCurrent">
            <Icon name="refresh" :size="17" />
          </button>
        </div>
      </header>

      <div class="panes">
        <template v-if="tab === 'chats'">
          <ChatList
            :chats="chats"
            :selected-key="selectedKey"
            :loading="loading.chats"
            :error="errors.chats"
            @select="selectChat"
            @delete="askDeleteChat"
            @refresh="loadChats()"
          />
          <ChatDetail
            :chat="chat"
            :loading="loading.chat"
            :error="errors.chat"
            :show-ids="showIds"
            :self-id="selfId"
            :planner="chat?.planner || status.planner || {}"
            :decisions="chat?.decisions || []"
            @back="backToList"
            @refresh="loadChat(selectedKey, true)"
            @delete="askDeleteChat"
            @image="(src) => (lightboxSrc = src)"
            @toggle-ids="toggleIds"
          />
        </template>

        <DecisionsPane
          v-else-if="tab === 'decisions'"
          :decisions="decisions"
          :selected-key="selectedKey"
          :selected-name="selectedName"
          :loading="loading.decisions"
          :error="errors.decisions"
          @clear="askClearDecisions"
          @select="openFromDecision"
        />

        <TogglePane
          v-else-if="tab === 'tools'"
          kind="tool"
          :items="tools"
          :loading="loading.tools"
          :error="errors.tools"
          @toggle="toggleTool"
        />

        <CompanionPane v-else-if="tab === 'companion'" />

        <TogglePane
          v-else-if="tab === 'plugins'"
          kind="plugin"
          :items="plugins"
          :loading="loading.plugins"
          :error="errors.plugins"
          @toggle="togglePlugin"
        />
      </div>
    </div>

    <Lightbox :src="lightboxSrc" @close="lightboxSrc = ''" />

    <ConfirmDialog
      :open="confirmState.open"
      :title="confirmState.title"
      :message="confirmState.message"
      :confirm-text="confirmState.confirmText"
      :danger="confirmState.danger"
      :busy="confirmState.busy"
      @confirm="runConfirm"
      @cancel="closeConfirm"
    />

    <ToastHost />
  </div>
</template>
