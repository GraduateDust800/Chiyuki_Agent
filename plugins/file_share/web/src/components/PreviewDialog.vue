<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import Icon from './Icon.vue';
import {
  extOf,
  formatBytes,
  formatDateTime,
  previewKind,
} from '../utils';

const props = defineProps({
  file: { type: Object, required: true },
});
const emit = defineEmits(['close', 'download', 'copy']);

const failed = ref(false);
const textContent = ref('');
const textLoading = ref(false);
const textError = ref('');
const dialogRef = ref(null);

const ext = computed(() => extOf(props.file));
const extLabel = computed(() => (ext.value ? ext.value.toUpperCase() : 'FILE'));

const kind = computed(() => previewKind(props.file));
const iconName = computed(() => {
  switch (props.file.category) {
    case 'image':
      return 'image';
    case 'document':
      return 'document';
    case 'archive':
      return 'archive';
    case 'media':
      return 'media';
    case 'code':
      return 'code';
    default:
      return 'file';
  }
});

const inlineSrc = computed(() => {
  try {
    const url = new URL(props.file.url, window.location.origin);
    url.searchParams.set('inline', '1');
    return url.href;
  } catch {
    return props.file.url;
  }
});

function onKeydown(event) {
  if (event.key === 'Escape') {
    event.stopPropagation();
    emit('close');
  }
}

async function loadText() {
  if (props.file.size > 512 * 1024) {
    textError.value = '文件较大，请下载后查看';
    return;
  }
  textLoading.value = true;
  textError.value = '';
  try {
    const response = await fetch(props.file.url, { cache: 'no-store' });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    textContent.value = await response.text();
  } catch {
    textError.value = '无法读取文件内容，请下载后查看';
  } finally {
    textLoading.value = false;
  }
}

onMounted(() => {
  document.body.classList.add('dialog-open');
  window.addEventListener('keydown', onKeydown);
  if (kind.value === 'text') loadText();
  window.setTimeout(() => dialogRef.value?.focus(), 30);
});

onBeforeUnmount(() => {
  document.body.classList.remove('dialog-open');
  window.removeEventListener('keydown', onKeydown);
});
</script>

<template>
  <Teleport to="body">
    <Transition name="dialog" appear>
      <div class="dialog-backdrop" @click.self="emit('close')">
        <div
          ref="dialogRef"
          class="dialog-panel"
          role="dialog"
          aria-modal="true"
          :aria-label="`预览 ${file.name}`"
          tabindex="-1"
        >
          <header class="dialog-head">
            <span class="dialog-icon" :data-cat="file.category">
              <img
                v-if="file.kind === 'image' && !failed"
                :src="file.url"
                :alt="file.name"
                @error="failed = true"
              />
              <Icon v-else :name="iconName" :size="20" :stroke-width="1.6" />
            </span>
            <div class="dialog-title">
              <h2 :title="file.name">{{ file.name }}</h2>
              <p>
                <span>{{ extLabel }}</span>
                <span class="dot" aria-hidden="true"></span>
                <span>{{ formatBytes(file.size) }}</span>
                <span class="dot" aria-hidden="true"></span>
                <span>{{ formatDateTime(file.mtime) }}</span>
              </p>
            </div>
            <button type="button" class="icon-btn" aria-label="关闭预览" @click="emit('close')">
              <Icon name="x" :size="18" />
            </button>
          </header>

          <div class="dialog-body" :class="`is-${kind}`">
            <img
              v-if="kind === 'image' && !failed"
              class="preview-image"
              :src="file.url"
              :alt="file.name"
              @error="failed = true"
            />
            <video
              v-else-if="kind === 'video'"
              class="preview-video"
              :src="inlineSrc"
              controls
              autoplay
              playsinline
            ></video>
            <audio
              v-else-if="kind === 'audio'"
              class="preview-audio"
              :src="inlineSrc"
              controls
              autoplay
            ></audio>
            <iframe
              v-else-if="kind === 'pdf'"
              class="preview-pdf"
              :src="inlineSrc"
              :title="file.name"
            ></iframe>
            <div v-else-if="kind === 'text'" class="preview-text-wrap">
              <div v-if="textLoading" class="preview-loading">
                <span class="spinner"></span> 正在读取…
              </div>
              <p v-else-if="textError" class="preview-note">{{ textError }}</p>
              <pre v-else class="preview-text">{{ textContent }}</pre>
            </div>
            <div v-else class="preview-empty">
              <span class="preview-empty-icon" :data-cat="file.category">
                <Icon :name="iconName" :size="40" :stroke-width="1.4" />
              </span>
              <h3>这种文件无法在页面内预览</h3>
              <p>下载后用本地应用打开即可。</p>
            </div>
          </div>

          <footer class="dialog-foot">
            <span class="dialog-mime" :title="file.mime || extLabel">
              {{ file.mime || extLabel }}
            </span>
            <div class="dialog-actions">
              <button type="button" class="btn tonal" @click="emit('copy', file)">
                <Icon name="copy" :size="16" /> 复制链接
              </button>
              <button type="button" class="btn primary" @click="emit('download', file)">
                <Icon name="download" :size="16" /> 下载文件
              </button>
            </div>
          </footer>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>
