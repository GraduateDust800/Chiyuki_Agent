<script setup>
import { computed, reactive } from 'vue'
import { isNumericId, mediaSrc, fileSize, forwardTime } from '../utils'

const props = defineProps({
  segments: { type: Array, default: () => [] },
  content: { type: String, default: '' },
  depth: { type: Number, default: 0 },
  selfName: { type: String, default: '千雪' },
})

const emit = defineEmits(['image', 'jump'])

const failed = reactive(new Set())

const items = computed(() => {
  if (Array.isArray(props.segments) && props.segments.length) {
    return props.segments
  }
  const text = String(props.content || '').trim()
  return text ? [{ type: 'text', text }] : []
})

function srcOf(seg) {
  return mediaSrc(seg)
}

function markFailed(key) {
  failed.add(key)
}

function faceUrl(seg) {
  const id = String(seg.id || '').trim()
  return isNumericId(id)
    ? `https://qzonestyle.gtimg.cn/qzone/em/e${encodeURIComponent(id)}.gif`
    : ''
}

function quoteImage(image) {
  return mediaSrc(image)
}

function quoteSender(seg) {
  const quote = seg.quote || {}
  if (quote.sender) return quote.sender
  if (quote.role === 'assistant') return props.selfName
  return '引用消息'
}

function quoteTarget(seg) {
  const quote = seg.quote || {}
  return { id: String(quote.id || seg.id || ''), mid: String(quote.mid || '') }
}

function canJump(seg) {
  const target = quoteTarget(seg)
  return Boolean(target.id || target.mid)
}

function jump(seg) {
  if (!canJump(seg)) return
  emit('jump', quoteTarget(seg))
}

function openImage(src) {
  if (src) emit('image', src)
}
</script>

<template>
  <div class="rich">
    <template v-for="(seg, index) in items" :key="index">
      <!-- plain text -->
      <span v-if="seg.type === 'text'" class="rich-text">{{ seg.text }}</span>

      <!-- @mention -->
      <span v-else-if="seg.type === 'at'" class="rich-at">{{
        seg.label || `@${seg.qq}`
      }}</span>

      <!-- quoted / replied message -->
      <div
        v-else-if="seg.type === 'reply'"
        class="quote"
        :class="{ linkable: canJump(seg) }"
        :title="canJump(seg) ? '点击定位到被引用的消息' : ''"
        @click="jump(seg)"
      >
        <div class="quote-head">
          <svg
            class="quote-icon"
            width="12"
            height="12"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2.2"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <path d="M9 14L4 9l5-5M4 9h9a7 7 0 0 1 7 7v2" />
          </svg>
          <span class="quote-sender">{{ quoteSender(seg) }}</span>
          <code class="quote-id" v-if="seg.quote && seg.quote.id">{{ seg.quote.id }}</code>
          <code class="quote-id" v-else-if="seg.id">{{ seg.id }}</code>
        </div>
        <div class="quote-body" v-if="seg.quote && seg.quote.text">
          {{ seg.quote.text }}
        </div>
        <div class="quote-media" v-if="seg.quote && (seg.quote.images || []).length">
          <img
            v-for="(image, imageIndex) in seg.quote.images"
            :key="imageIndex"
            :src="quoteImage(image)"
            alt=""
            loading="lazy"
            decoding="async"
            referrerpolicy="no-referrer"
            @error="markFailed(`quote-${imageIndex}-${image}`)"
          />
        </div>
        <div class="quote-files" v-if="seg.quote && (seg.quote.files || []).length">
          <span
            v-for="(name, fileIndex) in seg.quote.files"
            :key="fileIndex"
            class="chip tiny"
            >📄 {{ name }}</span
          >
        </div>
        <div
          class="quote-empty"
          v-if="
            !(seg.quote && (seg.quote.text || (seg.quote.images || []).length ||
              (seg.quote.files || []).length))
          "
        >
          引用的消息内容未保存
        </div>
      </div>

      <!-- picture -->
      <template v-else-if="seg.type === 'image'">
        <button
          v-if="srcOf(seg) && !failed.has(srcOf(seg))"
          class="media image"
          type="button"
          @click="openImage(srcOf(seg))"
        >
          <img
            :src="srcOf(seg)"
            alt=""
            loading="lazy"
            decoding="async"
            referrerpolicy="no-referrer"
            @error="markFailed(srcOf(seg))"
          />
        </button>
        <span v-else class="chip media-chip">
          <span class="media-chip-label">图片</span>
          <span v-if="seg.desc" class="media-chip-desc">{{ seg.desc }}</span>
        </span>
      </template>

      <!-- 表情包 / 商城表情 -->
      <template v-else-if="seg.type === 'emoji'">
        <button
          v-if="srcOf(seg) && !failed.has(srcOf(seg))"
          class="media emoji"
          type="button"
          @click="openImage(srcOf(seg))"
        >
          <img
            :src="srcOf(seg)"
            alt=""
            loading="lazy"
            decoding="async"
            referrerpolicy="no-referrer"
            @error="markFailed(srcOf(seg))"
          />
          <span v-if="seg.name" class="media-label">{{ seg.name }}</span>
        </button>
        <span v-else class="chip media-chip">
          <span class="media-chip-label">表情包</span>
          <span v-if="seg.name || seg.desc" class="media-chip-desc">{{
            seg.desc || seg.name
          }}</span>
        </span>
      </template>

      <!-- QQ 系统小表情 -->
      <template v-else-if="seg.type === 'face'">
        <img
          v-if="faceUrl(seg) && !failed.has(faceUrl(seg))"
          class="face"
          :src="faceUrl(seg)"
          alt="[表情]"
          loading="lazy"
          decoding="async"
          referrerpolicy="no-referrer"
          @error="markFailed(faceUrl(seg))"
        />
        <span v-else class="chip tiny">表情</span>
      </template>

      <!-- voice -->
      <template v-else-if="seg.type === 'record'">
        <span v-if="!mediaSrc(seg)" class="chip media-chip">
          <span class="media-chip-label">语音</span>
          <span v-if="seg.seconds" class="media-chip-desc">{{ seg.seconds }}″</span>
        </span>
        <audio
          v-else
          class="voice"
          controls
          preload="none"
          :src="mediaSrc(seg)"
        ></audio>
      </template>

      <!-- file -->
      <template v-else-if="seg.type === 'file'">
        <a
          v-if="seg.url && /^https?:/i.test(String(seg.url))"
          class="file-chip"
          :href="seg.url"
          target="_blank"
          rel="noopener noreferrer"
        >
          <span class="file-icon">📄</span>
          <span class="file-name">{{ seg.name }}</span>
          <span v-if="seg.size" class="file-size">{{ fileSize(seg.size) }}</span>
        </a>
        <span v-else class="chip">
          文件：{{ seg.name }}<template v-if="seg.size">
            · {{ fileSize(seg.size) }}</template
          >
        </span>
      </template>

      <!-- video -->
      <template v-else-if="seg.type === 'video'">
        <video
          v-if="mediaSrc(seg)"
          class="video"
          controls
          preload="none"
          :src="mediaSrc(seg)"
        ></video>
        <span v-else class="chip media-chip">
          <span class="media-chip-label">视频</span>
          <span v-if="seg.name" class="media-chip-desc">{{ seg.name }}</span>
          <span v-if="seg.seconds" class="media-chip-desc">{{ seg.seconds }}″</span>
        </span>
      </template>

      <!-- json / xml card -->
      <template v-else-if="seg.type === 'card'">
        <span class="chip media-chip">
          <span class="media-chip-label">{{ seg.card_type === 'xml' ? 'XML卡片' : '卡片' }}</span>
          <span v-if="seg.text" class="media-chip-desc">{{ seg.text }}</span>
        </span>
      </template>

      <!-- link share -->
      <template v-else-if="seg.type === 'share'">
        <a
          v-if="seg.url && /^https?:/i.test(String(seg.url))"
          class="file-chip"
          :href="seg.url"
          target="_blank"
          rel="noopener noreferrer"
        >
          <span class="file-icon">🔗</span>
          <span class="file-name">{{ seg.title || seg.url }}</span>
        </a>
        <span v-else class="chip media-chip">
          <span class="media-chip-label">分享</span>
          <span v-if="seg.title" class="media-chip-desc">{{ seg.title }}</span>
        </span>
      </template>

      <!-- music card -->
      <template v-else-if="seg.type === 'music'">
        <a
          v-if="seg.url && /^https?:/i.test(String(seg.url))"
          class="file-chip"
          :href="seg.url"
          target="_blank"
          rel="noopener noreferrer"
        >
          <span class="file-icon">🎵</span>
          <span class="file-name">{{ seg.title }}<template v-if="seg.artist"> - {{ seg.artist }}</template></span>
        </a>
        <span v-else class="chip media-chip">
          <span class="media-chip-label">音乐</span>
          <span v-if="seg.title" class="media-chip-desc">{{ seg.title }}<template v-if="seg.artist"> - {{ seg.artist }}</template></span>
        </span>
      </template>

      <!-- location -->
      <template v-else-if="seg.type === 'location'">
        <span class="chip media-chip">
          <span class="media-chip-label">位置</span>
          <span v-if="seg.title || seg.address" class="media-chip-desc">{{
            seg.title && seg.address && seg.address !== seg.title
              ? `${seg.title}（${seg.address}）`
              : (seg.title || seg.address)
          }}</span>
        </span>
      </template>

      <!-- contact card -->
      <template v-else-if="seg.type === 'contact'">
        <span class="chip media-chip">
          <span class="media-chip-label">{{ seg.contact_type === 'group' ? '群名片' : '好友名片' }}</span>
          <span v-if="seg.id" class="media-chip-desc">{{ seg.id }}</span>
        </span>
      </template>

      <!-- markdown -->
      <template v-else-if="seg.type === 'markdown'">
        <span class="rich-text">{{ seg.text }}</span>
      </template>

      <!-- merged chat record -->
      <details
        v-else-if="seg.type === 'forward'"
        class="forward"
        :class="{ 'forward-unavailable': seg.unavailable || !(seg.nodes || []).length }"
      >
        <summary class="forward-head">
          <span class="forward-icon">🗂</span>
          <span class="forward-title">{{ seg.title || '聊天记录' }}</span>
          <span class="forward-count">{{
            seg.summary ||
            ((seg.nodes || []).length
              ? `${seg.nodes.length} 条消息`
              : '协议端无法展开')
          }}</span>
          <span class="forward-caret" v-if="(seg.nodes || []).length">▾</span>
        </summary>
        <div v-if="(seg.nodes || []).length && depth < 4" class="forward-body">
          <div v-for="(node, nodeIndex) in seg.nodes" :key="nodeIndex" class="forward-node">
            <div class="forward-node-head">
              <span class="forward-node-name">{{ node.name || '未知用户' }}</span>
              <span v-if="node.time" class="forward-node-time">{{
                forwardTime(node.time)
              }}</span>
            </div>
            <RichContent
              :segments="node.segments || []"
              :depth="depth + 1"
              :self-name="selfName"
            />
          </div>
        </div>
      </details>

      <!-- anything unknown: a quiet placeholder instead of dropping it -->
      <span v-else class="chip tiny">{{ seg.type || '未知' }}</span>
    </template>
  </div>
</template>
