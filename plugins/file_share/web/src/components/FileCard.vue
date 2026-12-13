<script setup>
import { computed, ref, watch } from 'vue';
import Icon from './Icon.vue';
import {
  extOf,
  formatBytes,
  formatDateTime,
  formatRelative,
  previewKind,
} from '../utils';

const props = defineProps({
  file: { type: Object, required: true },
  index: { type: Number, default: 0 },
});
defineEmits(['preview', 'download', 'copy']);

const failed = ref(false);
watch(
  () => props.file.name,
  () => {
    failed.value = false;
  },
);

const ext = computed(() => extOf(props.file));
const extLabel = computed(() => (ext.value ? ext.value.slice(0, 5).toUpperCase() : 'FILE'));
const isImage = computed(() => props.file.kind === 'image' && !failed.value);
const canPreview = computed(() => previewKind(props.file) !== 'none');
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
const delay = computed(() => `${Math.min(props.index, 14) * 28}ms`);
</script>

<template>
  <article class="file-card" :style="{ '--delay': delay }">
    <div class="file-media" :class="{ 'has-thumb': isImage }" :data-cat="file.category">
      <img
        v-if="isImage"
        class="file-thumb"
        :src="file.url"
        :alt="file.name"
        loading="lazy"
        decoding="async"
        @error="failed = true"
      />
      <div v-else class="file-glyph" :data-cat="file.category">
        <Icon :name="iconName" :size="44" :stroke-width="1.45" />
      </div>

      <span class="file-ext-badge" :class="{ 'on-thumb': isImage }">{{ extLabel }}</span>

      <button
        v-if="file.isImage"
        type="button"
        class="media-action"
        :aria-label="`预览 ${file.name}`"
        @click="$emit('preview', file)"
      >
        <Icon name="eye" :size="17" />
        <span>预览</span>
      </button>
    </div>

    <div class="file-body">
      <h3 class="file-name" :title="file.name">{{ file.name }}</h3>
      <p class="file-meta">
        <span>{{ formatBytes(file.size) }}</span>
        <span class="dot" aria-hidden="true"></span>
        <span :title="formatDateTime(file.mtime)">{{ formatRelative(file.mtime) }}</span>
      </p>
      <div class="file-actions">
        <button
          v-if="canPreview"
          type="button"
          class="mini-btn"
          title="预览"
          aria-label="预览"
          @click="$emit('preview', file)"
        >
          <Icon name="eye" :size="17" />
        </button>
        <button
          type="button"
          class="mini-btn"
          title="下载"
          aria-label="下载"
          @click="$emit('download', file)"
        >
          <Icon name="download" :size="17" />
        </button>
        <button
          type="button"
          class="mini-btn"
          title="复制下载链接"
          aria-label="复制下载链接"
          @click="$emit('copy', file)"
        >
          <Icon name="copy" :size="17" />
        </button>
      </div>
    </div>
  </article>
</template>
