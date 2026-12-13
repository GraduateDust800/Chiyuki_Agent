<script setup>
import { computed } from 'vue';
import Icon from './Icon.vue';
import { formatBytes, formatCount, formatRelative, formatDateTime } from '../utils';

const props = defineProps({
  stats: { type: Object, default: () => ({}) },
});

const cards = computed(() => [
  {
    key: 'count',
    tone: 'primary',
    icon: 'folder',
    label: '文件总数',
    value: formatCount(props.stats?.count),
    note: '由 file_share 服务托管',
  },
  {
    key: 'images',
    tone: 'info',
    icon: 'image',
    label: '图片文件',
    value: formatCount(props.stats?.images),
    note: '支持在页面内直接预览',
  },
  {
    key: 'size',
    tone: 'success',
    icon: 'database',
    label: '占用空间',
    value: formatBytes(props.stats?.total_size),
    note: props.stats?.latest_mtime
      ? `最近更新 ${formatRelative(props.stats.latest_mtime)}`
      : '还没有共享文件',
    title: props.stats?.latest_mtime ? formatDateTime(props.stats.latest_mtime) : '',
  },
]);
</script>

<template>
  <section class="metric-grid" aria-label="文件概览">
    <article
      v-for="card in cards"
      :key="card.key"
      class="metric-card"
      :class="`metric-card--${card.tone}`"
    >
      <span class="metric-icon"><Icon :name="card.icon" :size="22" /></span>
      <div class="metric-content">
        <h2 class="metric-label">{{ card.label }}</h2>
        <div class="metric-value" :title="card.title || undefined">{{ card.value }}</div>
        <p class="metric-note">{{ card.note }}</p>
      </div>
    </article>
  </section>
</template>
