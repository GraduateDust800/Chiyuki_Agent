<script setup>
import Icon from './Icon.vue';

defineProps({
  search: { type: String, default: '' },
  category: { type: String, default: 'all' },
  sort: { type: String, default: 'newest' },
  view: { type: String, default: 'grid' },
  counts: { type: Object, default: () => ({}) },
  categories: { type: Array, default: () => [] },
});

defineEmits([
  'update:search',
  'update:category',
  'update:sort',
  'update:view',
]);

const sortOptions = [
  { value: 'newest', label: '最新上传' },
  { value: 'oldest', label: '最早上传' },
  { value: 'name', label: '名称 A → Z' },
  { value: 'name-desc', label: '名称 Z → A' },
  { value: 'size-desc', label: '体积从大到小' },
  { value: 'size-asc', label: '体积从小到大' },
];
</script>

<template>
  <section class="panel toolbar-panel">
    <div class="toolbar-row">
      <div class="search-box">
        <Icon name="search" :size="17" class="search-icon" />
        <input
          :value="search"
          type="search"
          placeholder="搜索文件名…"
          aria-label="搜索文件名"
          autocomplete="off"
          spellcheck="false"
          @input="$emit('update:search', $event.target.value)"
        />
        <button
          v-if="search"
          type="button"
          class="search-clear"
          aria-label="清空搜索"
          @click="$emit('update:search', '')"
        >
          <Icon name="x" :size="14" />
        </button>
      </div>

      <div class="toolbar-spacer"></div>

      <label class="select-wrap" title="排序方式">
        <Icon name="sort" :size="16" class="select-icon" />
        <select
          :value="sort"
          aria-label="排序方式"
          @change="$emit('update:sort', $event.target.value)"
        >
          <option v-for="option in sortOptions" :key="option.value" :value="option.value">
            {{ option.label }}
          </option>
        </select>
        <Icon name="chevron" :size="15" class="select-arrow" />
      </label>

      <div class="segmented" role="group" aria-label="视图切换">
        <button
          type="button"
          :class="{ active: view === 'grid' }"
          :aria-pressed="view === 'grid'"
          title="网格视图"
          @click="$emit('update:view', 'grid')"
        >
          <Icon name="grid" :size="17" />
        </button>
        <button
          type="button"
          :class="{ active: view === 'list' }"
          :aria-pressed="view === 'list'"
          title="列表视图"
          @click="$emit('update:view', 'list')"
        >
          <Icon name="list" :size="17" />
        </button>
      </div>
    </div>

    <div class="toolbar-row chips-row">
      <button
        v-for="item in categories"
        :key="item.key"
        type="button"
        class="chip"
        :class="{ active: category === item.key }"
        @click="$emit('update:category', item.key)"
      >
        {{ item.label }}
        <span class="chip-count">{{ counts[item.key] || 0 }}</span>
      </button>
    </div>
  </section>
</template>
