<script setup>
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import { toast } from '../utils'

const state = ref(null)
const loading = ref(true)
const saving = ref(false)
const draft = ref({})
const customText = ref('')
const selectedKey = ref('')
const newTarget = ref('')
const templateText = ref('')
const selectedTemplate = ref('')
const triggerMode = ref('random')
const placeholders = [
  ['date', '日期'], ['time', '时间'], ['weekday', '星期'], ['day_period', '时段'],
  ['user_name', '用户名称'], ['assistant_name', '机器人名称'], ['chat_name', '会话标识'],
  ['last_user_message', '最近用户消息'], ['minutes_since_last_user', '未回复分钟数'],
]
const placeholderHelp = {
  date: '当前日期（YYYY-MM-DD）',
  time: '当前时间（HH:MM）',
  weekday: '当前星期，例如星期二',
  day_period: '早晨 / 上午 / 中午 / 下午 / 傍晚 / 晚上 / 深夜',
  user_name: '群聊取最近发言者，私聊取对方；未知时用 QQ 号',
  assistant_name: '当前配置中的机器人名称',
  chat_name: '例如 group:123456',
  last_user_message: '该会话最近一条用户消息，无消息时标记为暂无',
  minutes_since_last_user: '距离最近用户消息的分钟数，无消息时为 unknown',
}

const settings = computed(() => state.value?.settings || {})
const sleeping = computed(() => Boolean(state.value?.sleeping))
const remaining = computed(() => state.value?.sleep_remaining_minutes || 0)
const targets = computed(() => state.value?.chats || [])

async function load() {
  try {
    state.value = await api.companion()
    if (!draft.value.sleep_start) draft.value = JSON.parse(JSON.stringify(settings.value))
    if (!selectedKey.value) selectedKey.value = targets.value[0]?.key || ''
  } catch (e) {
    toast(e.message, 'error')
  } finally {
    loading.value = false
  }
}

async function save() {
  saving.value = true
  try {
    const data = await api.saveCompanion({ ...draft.value })
    state.value.settings = data.settings
    state.value.chats = Object.entries(data.settings.targets).map(([key, enabled]) => ({
      ...targets.value.find((item) => item.key === key), key, enabled, silent: false,
    }))
    draft.value = JSON.parse(JSON.stringify(data.settings))
    toast('陪伴设置已保存，明早见喵～', 'ok')
  } catch (e) {
    toast(e.message, 'error')
  } finally {
    saving.value = false
  }
}

async function toggleTarget(key) {
  const target = targets.value.find((item) => item.key === key)
  draft.value.targets[key] = !target?.enabled
  await save()
}

async function trigger() {
  if (!selectedKey.value) return toast('请先选择一个会话', 'error')
  if (triggerMode.value === 'template' && !selectedTemplate.value) return toast('请选择一个提示词模板', 'error')
  if (triggerMode.value === 'direct' && !customText.value.trim()) return toast('请输入要发送的消息正文（将直接发送）', 'error')
  try {
    const result = await api.triggerCompanion(
      selectedKey.value,
      triggerMode.value === 'direct' ? customText.value : '',
      triggerMode.value === 'template' ? selectedTemplate.value : '',
    )
    if (!result.success) return toast(result.error || '发送失败', 'error')
    toast('主动消息已交给千雪啦', 'ok')
    customText.value = ''
  } catch (e) {
    toast(e.message, 'error')
  }
}

function addTarget() {
  const key = (newTarget.value || selectedKey.value).trim()
  if (!/^(private|group):[^\s]+$/.test(key)) return toast('会话格式应为 private:QQ号 或 group:群号', 'error')
  draft.value.targets[key] = true
  newTarget.value = ''
  selectedKey.value = key
  save()
}

function addTemplate() {
  const text = templateText.value.trim()
  if (!text) return
  draft.value.templates.push(text)
  selectedTemplate.value = text
  templateText.value = ''
}

function insertPlaceholder(name) {
  const token = `{{${name}}}`
  templateText.value = templateText.value
    ? `${templateText.value.trimEnd()} ${token}`
    : token
}

function placeholderToken(name) {
  return '{{' + name + '}}'
}

function removeTemplate(index) {
  draft.value.templates.splice(index, 1)
}

function wakeNow() {
  draft.value.sleep_enabled = false
  save()
}

onMounted(load)
</script>

<template>
  <section class="companion-pane" :aria-busy="loading">
    <div class="companion-scroll">
      <header class="companion-hero">
        <div>
          <span class="eyebrow">WAIFU COMPANION</span>
          <h2>把日常，过成陪伴。</h2>
          <p>作息、牵挂与不期而至的问候，都交给千雪。</p>
        </div>
        <div class="moon-orb" :class="{ asleep: sleeping }">
          <span>{{ sleeping ? 'zZ' : '☾' }}</span>
          <small>{{ sleeping ? `还有 ${remaining} 分钟醒来` : '清醒着，等你来' }}</small>
        </div>
        <button class="master-switch" :class="{ on: draft.enabled }" @click="draft.enabled = !draft.enabled">
          <i />{{ draft.enabled ? '陪伴功能已启用' : '陪伴功能已停用' }}
        </button>
      </header>

      <div v-if="loading" class="companion-empty">正在读取陪伴状态…</div>
      <template v-else-if="state.success !== false">
        <div class="companion-grid">
          <article class="companion-card schedule-card">
            <div class="card-heading">
              <div><span class="card-icon">☾</span><h3>睡眠作息</h3></div>
              <button class="switch" :class="{ on: draft.sleep_enabled }" aria-label="切换睡眠作息" @click="draft.sleep_enabled = !draft.sleep_enabled"><i /></button>
            </div>
            <p class="card-desc">睡着时只悄悄记下消息，不调用模型，也不打扰任何人。</p>
            <div class="time-range">
              <label><span>入睡</span><input v-model="draft.sleep_start" type="time" :disabled="!draft.sleep_enabled"></label>
              <span class="time-dash">→</span>
              <label><span>醒来</span><input v-model="draft.sleep_end" type="time" :disabled="!draft.sleep_enabled"></label>
            </div>
            <div class="sleep-status" :class="{ off: !draft.sleep_enabled }">
              <span class="status-dot" />
              {{ !draft.sleep_enabled ? '作息已关闭' : sleeping ? '千雪正在睡觉' : draft.sleep_start > draft.sleep_end ? '已设置跨夜睡眠' : '千雪当前清醒' }}
            </div>
            <button v-if="sleeping" class="text-button" @click="wakeNow">现在就叫醒她</button>
          </article>

          <article class="companion-card proactive-card">
            <div class="card-heading">
              <div><span class="card-icon">✧</span><h3>主动陪伴</h3></div>
              <button class="switch" :class="{ on: draft.proactive_enabled }" aria-label="切换主动陪伴" @click="draft.proactive_enabled = !draft.proactive_enabled"><i /></button>
            </div>
            <p class="card-desc">从提示词模板里挑一个，让 AI 以自己的身份生成消息，直接发给你。</p>
            <div class="interval-inputs">
              <label><span>最短间隔</span><div><input v-model.number="draft.proactive_min_minutes" type="number" min="5" max="1440"><em>分钟</em></div></label>
              <label><span>最长间隔</span><div><input v-model.number="draft.proactive_max_minutes" type="number" min="5" max="1440"><em>分钟</em></div></label>
            </div>
            <label class="timeout-input"><span>未回复后暂停</span><div><input v-model.number="draft.proactive_reply_timeout_minutes" type="number" min="5" max="10080"><em>分钟</em></div></label>
            <div class="soft-note">主动消息发出后先等待回复。超过设定时间仍未收到消息，就停止主动发起；只有你回一次，才会重新开始。仅在清醒、非静默、陪伴模式且会话空闲时发送。</div>
          </article>
        </div>

        <div class="companion-grid lower-grid">
          <article class="companion-card targets-card">
            <div class="card-heading"><div><span class="card-icon">♡</span><h3>陪伴会话</h3></div><span class="count-chip">{{ targets.filter(t => t.enabled).length }} 个启用</span></div>
            <p class="card-desc">先为会话启用，再用 <code>/mode waifu</code> 切换模式。私聊直接发给对方，群聊直接发到群里，不冒充任何用户。</p>
            <div v-if="!targets.length" class="target-empty">还没有陪伴会话。先添加一个目标：</div>
            <form class="add-target" @submit.prevent="addTarget">
              <select v-model="selectedKey">
                <option value="" disabled>选择已有会话</option>
                <option v-for="target in targets" :key="target.key" :value="target.key">{{ target.key }}</option>
              </select>
              <input v-model="newTarget" placeholder="或输入 private:QQ号 / group:群号" aria-label="会话 key">
              <button type="submit">添加</button>
            </form>
            <div class="target-list">
              <div v-for="target in targets" :key="target.key" class="target-row">
                <div><strong>{{ target.key }}</strong><span>{{ target.mode === 'waifu' ? '陪伴模式' : '未切换陪伴模式' }} · {{ target.silent ? '静默中' : '非静默' }}<template v-if="target.awaiting_reply"> · {{ target.reply_timed_out ? '未回复，主动消息已暂停' : '等待你的回复' }}</template></span></div>
                <button class="switch" :class="{ on: target.enabled }" :aria-label="`切换 ${target.key}`" @click="toggleTarget(target.key)"><i /></button>
              </div>
            </div>
          </article>

          <article class="companion-card template-card">
            <div class="card-heading"><div><span class="card-icon">✎</span><h3>提示词模板</h3></div><span class="count-chip">{{ draft.templates?.length || 0 }} 条</span></div>
            <p class="card-desc">模板是给 AI 的系统指令，不会原样发送。支持 <code v-pre>{{占位符}}</code>，发起时自动替换。例如<span v-pre>「现在是{{day_period}}，自然地关心{{user_name}}今天累不累，只问一句」</span>。</p>
            <details class="placeholder-help">
              <summary>占位符与系统来源标签</summary>
              <p>程序会自动注入 <code>&lt;system_notice source="waifu_companion"&gt;</code> 标签，明确告诉 LLM：这是陪伴程序发起的系统指令，不是用户消息。占位符中的聊天内容也只作为数据使用。</p>
              <div class="placeholder-chips">
                <button v-for="[name, label] in placeholders" :key="name" type="button" :title="placeholderHelp[name]" @click="insertPlaceholder(name)">{{ placeholderToken(name) }} · {{ label }}</button>
              </div>
              <p class="placeholder-note">点击填入上方模板。未知占位符会原样保留；已有设置中的旧模板不会自动改写，可手动添加占位符后保存。</p>
            </details>
            <div class="template-list">
              <div v-for="(template, index) in draft.templates" :key="index" class="template-row"><span>{{ template }}</span><button aria-label="删除模板" @click="removeTemplate(index)">×</button></div>
            </div>
            <textarea v-model="templateText" maxlength="1000" placeholder="描述想让她自然地开启什么话题…" @keyup.enter="addTemplate"></textarea>
            <div class="add-template"><span class="template-hint">AI 自己发消息 · 自动延续上下文</span><button :disabled="!templateText.trim()" @click="addTemplate">添加</button></div>
          </article>
        </div>

        <article class="companion-card trigger-card">
          <div><h3>现在，让她主动一次</h3><p>选指定提示词模板，让 AI 自己发消息；也可直接发送写好的正文。</p></div>
          <div class="trigger-actions">
            <select v-model="selectedKey"><option value="" disabled>选择会话</option><option v-for="target in targets" :key="target.key" :value="target.key">{{ target.key }}</option></select>
            <select v-model="triggerMode" aria-label="发起方式"><option value="random">随机提示词模板</option><option value="template" :disabled="!draft.templates?.length">指定提示词模板</option><option value="direct">直接发送正文</option></select>
            <select v-if="triggerMode === 'template'" v-model="selectedTemplate" aria-label="选择提示词模板"><option value="" disabled>选择提示词模板</option><option v-for="(template, index) in draft.templates" :key="index" :value="template">{{ template }}</option></select>
            <input v-else-if="triggerMode === 'direct'" v-model="customText" placeholder="直接以机器人身份发送的消息">
            <button class="primary-button" @click="trigger">发起对话 ↗</button>
          </div>
        </article>

        <div class="save-bar"><span>设置会自动影响下一次主动消息调度</span><button class="primary-button" :disabled="saving" @click="save">{{ saving ? '保存中…' : '保存陪伴设置' }}</button></div>
      </template>
      <div v-else class="companion-empty">{{ state.error }}<br><small>请确认 waifu_mode 插件已启用，然后刷新。</small></div>
    </div>
  </section>
</template>

<style scoped>
.companion-pane { grid-column: 1 / -1; min-height: 0; overflow: hidden; background: var(--bg, #f7f7fb); }
.companion-scroll { height: 100%; overflow-y: auto; padding: 28px; }
.companion-hero { position: relative; display: flex; justify-content: space-between; align-items: center; padding: 26px 30px; border-radius: 22px; color: #fff; background: radial-gradient(circle at 85% 20%, #6966b9 0, transparent 40%), linear-gradient(120deg, #262744, #45436d); box-shadow: 0 16px 40px #29284b22; margin-bottom: 22px; }
.master-switch { position: absolute; right: 24px; bottom: 12px; display: flex; align-items: center; gap: 6px; border: 0; color: #fff9; background: none; font-size: 10px; cursor: pointer; }
.master-switch i { width: 6px; height: 6px; border-radius: 50%; background: #888; }
.master-switch.on i { background: #7ee2b8; box-shadow: 0 0 7px #7ee2b8; }
.eyebrow { font-size: 10px; letter-spacing: .22em; opacity: .65; }
.companion-hero h2 { margin: 8px 0 7px; font-size: 27px; font-weight: 600; letter-spacing: .03em; }
.companion-hero p { margin: 0; opacity: .65; font-size: 13px; }
.moon-orb { display: grid; place-items: center; width: 150px; height: 105px; border: 1px solid #ffffff26; border-radius: 50%; background: #ffffff0b; }
.moon-orb span { font-size: 38px; line-height: 1.1; color: #e6dcff; }
.moon-orb small { font-size: 11px; opacity: .65; }
.moon-orb.asleep span { font-size: 24px; letter-spacing: .1em; }
.companion-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 18px; margin-bottom: 18px; }
.lower-grid { align-items: start; }
.companion-card { border: 1px solid var(--border, #e7e6ef); border-radius: 18px; padding: 22px; background: var(--surface, #fff); box-shadow: 0 4px 18px #27254305; }
.card-heading { display: flex; justify-content: space-between; align-items: center; gap: 10px; }
.card-heading > div { display: flex; align-items: center; gap: 9px; }
.card-heading h3, .trigger-card h3 { margin: 0; font-size: 15px; font-weight: 650; }
.card-icon { display: grid; place-items: center; width: 28px; height: 28px; border-radius: 9px; color: #7569b7; background: #f0edfc; font-size: 17px; }
.card-desc { color: var(--muted, #858396); font-size: 12px; line-height: 1.8; margin: 13px 0 18px; }
.card-desc code { padding: 2px 5px; border-radius: 4px; background: var(--surface-2, #f3f2f8); }
.switch { width: 38px; height: 22px; padding: 3px; border: 0; border-radius: 20px; cursor: pointer; background: #d5d3df; transition: .2s; flex: none; }
.switch i { display: block; width: 16px; height: 16px; border-radius: 50%; background: white; box-shadow: 0 1px 3px #0002; transition: .2s; }
.switch.on { background: #8375c9; }
.switch.on i { transform: translateX(16px); }
.time-range, .interval-inputs { display: flex; align-items: end; gap: 12px; }
.time-range label, .interval-inputs label { flex: 1; }
.time-range label > span, .interval-inputs label > span { display: block; font-size: 11px; color: var(--muted, #858396); margin-bottom: 7px; }
input, select { min-width: 0; border: 1px solid var(--border, #e4e2ed); border-radius: 9px; padding: 10px 11px; color: var(--text, #333143); background: var(--surface, #fff); font: inherit; font-size: 12px; outline: none; }
input:focus, select:focus { border-color: #9d8fd8; box-shadow: 0 0 0 3px #8f7dcc18; }
input:disabled { opacity: .45; }
.time-range input { width: 100%; }
.time-dash { padding-bottom: 10px; color: var(--muted, #aaa); }
.interval-inputs label > div, .timeout-input > div { display: flex; align-items: center; gap: 6px; }
.interval-inputs input, .timeout-input input { width: 100%; }
.timeout-input { display: block; margin-top: 14px; }
.timeout-input > span { display: block; font-size: 11px; color: var(--muted, #858396); margin-bottom: 7px; }
.interval-inputs em { font-style: normal; font-size: 11px; color: var(--muted, #858396); }
.sleep-status { display: flex; align-items: center; gap: 7px; margin-top: 16px; font-size: 11px; color: #716799; }
.sleep-status.off { color: var(--muted, #858396); }
.status-dot { width: 6px; height: 6px; border-radius: 50%; background: #8b7bc8; box-shadow: 0 0 0 4px #8b7bc814; }
.soft-note { margin-top: 16px; padding: 10px 12px; border-radius: 9px; background: var(--surface-2, #f7f6fb); color: var(--muted, #858396); font-size: 11px; line-height: 1.7; }
.text-button { margin-top: 10px; padding: 0; border: 0; color: #8170bc; background: none; font-size: 11px; cursor: pointer; }
.count-chip { font-size: 10px; padding: 4px 8px; border-radius: 20px; color: #7c70aa; background: var(--surface-2, #f4f2fa); white-space: nowrap; }
.add-target { display: flex; gap: 8px; margin-bottom: 13px; }
.add-target select { width: 145px; }
.add-target input { flex: 1; }
.add-target button, .add-template button { border: 0; border-radius: 9px; padding: 0 15px; color: #fff; background: #8778c5; font-size: 12px; cursor: pointer; }
.add-template button:disabled { opacity: .4; cursor: default; }
.target-empty { padding: 16px 0 8px; font-size: 12px; color: var(--muted, #858396); }
.placeholder-help { margin: -4px 0 14px; padding: 10px 12px; border-radius: 9px; background: var(--surface-2, #f7f6fb); font-size: 11px; line-height: 1.7; }
.placeholder-help summary { color: #7569b7; cursor: pointer; }
.placeholder-help p { margin: 9px 0 0; color: var(--muted, #858396); }
.placeholder-help code { padding: 2px 4px; border-radius: 4px; background: var(--surface, #fff); overflow-wrap: anywhere; }
.placeholder-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }
.placeholder-chips button { padding: 5px 8px; border: 1px solid var(--border, #e4e2ed); border-radius: 7px; color: #7569b7; background: var(--surface, #fff); font: inherit; font-size: 10px; cursor: pointer; }
.placeholder-chips button:hover { border-color: #9d8fd8; }
.placeholder-help .placeholder-note { font-size: 10px; }
.target-list, .template-list { max-height: 220px; overflow: auto; }
.target-row, .template-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 10px 0; border-top: 1px solid var(--border, #efedf4); }
.target-row strong { display: block; font-size: 12px; font-weight: 550; }
.target-row span { display: block; margin-top: 4px; font-size: 10px; color: var(--muted, #858396); }
.template-row { font-size: 12px; line-height: 1.6; }
.template-row button { border: 0; color: var(--muted, #aaa); background: none; cursor: pointer; font-size: 18px; }
.add-template { display: flex; gap: 8px; margin-top: 14px; align-items: center; }
.add-template .template-hint { flex: 1; color: var(--muted, #858396); font-size: 10px; line-height: 1.6; }
.template-card textarea { width: 100%; min-height: 78px; margin-top: 14px; resize: vertical; border: 1px solid var(--border, #e4e2ed); border-radius: 9px; padding: 10px 11px; color: var(--text, #333143); background: var(--surface, #fff); font: inherit; font-size: 12px; line-height: 1.7; outline: none; }
.template-card textarea:focus { border-color: #9d8fd8; box-shadow: 0 0 0 3px #8f7dcc18; }
.add-template input { flex: 1; }
.trigger-card { display: flex; justify-content: space-between; align-items: center; gap: 20px; flex-wrap: wrap; }
.trigger-card p { margin: 6px 0 0; font-size: 11px; color: var(--muted, #858396); }
.trigger-actions { display: flex; gap: 8px; flex-wrap: wrap; justify-content: flex-end; }
.trigger-actions select { width: 150px; }
.trigger-actions input { width: 175px; }
.primary-button { border: 0; border-radius: 10px; padding: 11px 18px; color: #fff; background: linear-gradient(120deg, #8575c2, #6860a5); font-size: 12px; font-weight: 550; cursor: pointer; white-space: nowrap; box-shadow: 0 5px 12px #7565b629; }
.primary-button:disabled { opacity: .55; cursor: default; }
.save-bar { display: flex; justify-content: flex-end; align-items: center; gap: 16px; padding: 20px 2px 4px; }
.save-bar span { font-size: 11px; color: var(--muted, #858396); }
.companion-empty { padding: 70px 20px; text-align: center; color: var(--muted, #858396); font-size: 13px; line-height: 2; }
@media (max-width: 1050px) { .companion-grid { grid-template-columns: 1fr; } .trigger-card { align-items: stretch; flex-direction: column; } .trigger-actions { flex-wrap: wrap; } }
@media (max-width: 600px) { .companion-scroll { padding: 14px; } .companion-hero { padding: 22px; } .companion-hero h2 { font-size: 22px; } .moon-orb { display: none; } .add-target { flex-wrap: wrap; } .add-target input { flex-basis: 100%; order: 3; } .trigger-actions > * { flex: 1 1 100%; } .save-bar { justify-content: space-between; } }
</style>
