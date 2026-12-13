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
</script>

<template>
  <div class="file-row">
    <div class="row-thumb" :data-cat="file.category">
      <img
        v-if="isImage"
        :src="file.url"
        :alt="file.name"
        loading="lazy"
        decoding="async"
        @error="failed = true"
      />
      <Icon v-else :name="iconName" :size="21" :stroke-width="1.6" />
    </div>

    <div class="row-name">
      <span class="row-title" :title="file.name">{{ file.name }}</span>
      <span class="row-sub">{{ extLabel }}{{ file.mime ? ` · ${file.mime}` : '' }}</span>
    </div>

    <span class="row-size">{{ formatBytes(file.size) }}</span>
    <span class="row-date" :title="formatDateTime(file.mtime)">{{ formatRelative(file.mtime) }}</span>

    <div class="row-actions">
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
</template>
