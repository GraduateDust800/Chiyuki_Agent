<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import Icon from './components/Icon.vue';
import MetricGrid from './components/MetricGrid.vue';
import FileCard from './components/FileCard.vue';
import FileRow from './components/FileRow.vue';
import FileToolbar from './components/FileToolbar.vue';
import PreviewDialog from './components/PreviewDialog.vue';
import { fetchFiles } from './api';
import {
  CATEGORIES,
  absoluteUrl,
  classify,
  formatBytes,
  formatCount,
} from './utils';

const THEME_KEY = 'file_share.theme';
const VIEW_KEY = 'file_share.view';
const AUTO_KEY = 'file_share.autorefresh';
// 自动刷新间隔：15 秒。文件列表接口只做一次目录扫描，轮询开销很小。
const AUTO_REFRESH_MS = 15000;

const rawFiles = ref([]);
const stats = ref({ count: 0, images: 0, total_size: 0, latest_mtime: null });
const loading = ref(true);
const refreshing = ref(false);
const error = ref('');

const search = ref('');
const category = ref('all');
const sort = ref('newest');
const view = ref(localStorage.getItem(VIEW_KEY) === 'list' ? 'list' : 'grid');
const autoRefresh = ref(localStorage.getItem(AUTO_KEY) !== 'off');

const previewFile = ref(null);
const toasts = ref([]);
const tokenInput = ref('');
let toastSeq = 0;
let loadSeq = 0;
let autoTimer = 0;
let hasLoaded = false;

const theme = ref(
  document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light',
);

const files = computed(() =>
  rawFiles.value.map((file) => ({
    ...file,
    category: classify(file),
    isImage: file.kind === 'image',
  })),
);

const counts = computed(() => {
  const result = {
    all: files.value.length,
    image: 0,
    document: 0,
    archive: 0,
    media: 0,
    code: 0,
    other: 0,
  };
  for (const file of files.value) {
    if (result[file.category] != null) result[file.category] += 1;
  }
  return result;
});

const visibleCategories = computed(() =>
  CATEGORIES.filter((item) => item.key === 'all' || counts.value[item.key] > 0),
);

watch(visibleCategories, (list) => {
  if (category.value !== 'all' && !list.some((item) => item.key === category.value)) {
    category.value = 'all';
  }
});

watch(view, (next) => {
  localStorage.setItem(VIEW_KEY, next);
});

const filtered = computed(() => {
  let list = files.value;
  const query = search.value.trim().toLowerCase();
  if (query) {
    list = list.filter((file) => file.name.toLowerCase().includes(query));
  }
  if (category.value !== 'all') {
    list = list.filter((file) => file.category === category.value);
  }
  const sorted = [...list];
  switch (sort.value) {
    case 'oldest':
      sorted.sort((a, b) => a.mtime - b.mtime);
      break;
    case 'name':
      sorted.sort((a, b) =>
        a.name.localeCompare(b.name, 'zh-Hans-CN', { numeric: true, sensitivity: 'base' }),
      );
      break;
    case 'name-desc':
      sorted.sort((a, b) =>
        b.name.localeCompare(a.name, 'zh-Hans-CN', { numeric: true, sensitivity: 'base' }),
      );
      break;
    case 'size-desc':
      sorted.sort((a, b) => b.size - a.size);
      break;
    case 'size-asc':
      sorted.sort((a, b) => a.size - b.size);
      break;
    default:
      sorted.sort((a, b) => b.mtime - a.mtime);
  }
  return sorted;
});

const isFiltering = computed(() => !!search.value.trim() || category.value !== 'all');
const errorIsToken = computed(() => /令牌|token/i.test(error.value));
const showErrorState = computed(() => !loading.value && !!error.value && files.value.length === 0);
const errorHint = computed(() => {
  if (errorIsToken.value) {
    return '文件服务启用了访问令牌。令牌可以在 plugins/config/file_share/config.yaml 的 server.token 中找到。';
  }
  const base = error.value.replace(/[。．.!！]+$/, '');
  return `${base}。请确认文件服务仍在运行，或稍后重试。`;
});

async function load(options = {}) {
  const silent = options.silent === true;
  const seq = ++loadSeq;
  if (silent) refreshing.value = true;
  else loading.value = true;
  error.value = '';
  try {
    const data = await fetchFiles();
    if (seq !== loadSeq) return;
    // 只在静默刷新时提示新文件，首次加载和手动刷新不打扰。
    if (hasLoaded && silent) {
      const known = new Set(rawFiles.value.map((file) => file.name));
      const added = data.files.filter((file) => !known.has(file.name));
      if (added.length === 1) {
        pushToast(`新文件：${added[0].name}`);
      } else if (added.length > 1) {
        pushToast(`新增 ${added.length} 个文件`);
      }
    }
    rawFiles.value = data.files;
    stats.value = { ...stats.value, ...data.stats };
    hasLoaded = true;
  } catch (exc) {
    if (seq !== loadSeq) return;
    error.value = exc?.message || '无法连接文件服务';
  } finally {
    if (seq === loadSeq) {
      loading.value = false;
      refreshing.value = false;
    }
  }
}

function autoTick() {
  // 后台标签页不轮询，切回来时由 visibilitychange 补一次。
  if (document.hidden) return;
  if (loading.value || refreshing.value) return;
  load({ silent: true });
}

function stopAutoRefresh() {
  if (autoTimer) {
    window.clearInterval(autoTimer);
    autoTimer = 0;
  }
}

function startAutoRefresh() {
  stopAutoRefresh();
  if (!autoRefresh.value) return;
  autoTimer = window.setInterval(autoTick, AUTO_REFRESH_MS);
}

watch(autoRefresh, (next) => {
  localStorage.setItem(AUTO_KEY, next ? 'on' : 'off');
  if (next) {
    startAutoRefresh();
    autoTick();
  } else {
    stopAutoRefresh();
  }
});

function resetFilters() {
  search.value = '';
  category.value = 'all';
}

function applyToken() {
  const token = tokenInput.value.trim();
  if (!token) return;
  const url = new URL(window.location.href);
  url.searchParams.set('token', token);
  window.history.replaceState(null, '', url);
  tokenInput.value = '';
  load();
}

function toggleTheme() {
  theme.value = theme.value === 'dark' ? 'light' : 'dark';
  document.documentElement.dataset.theme = theme.value;
  document.documentElement.style.colorScheme = theme.value;
  localStorage.setItem(THEME_KEY, theme.value);
}

function pushToast(message, tone = 'success') {
  const id = ++toastSeq;
  toasts.value.push({ id, message, tone });
  if (toasts.value.length > 4) toasts.value.shift();
  window.setTimeout(() => {
    toasts.value = toasts.value.filter((toast) => toast.id !== id);
  }, 2600);
}

function copyWithFallback(text) {
  if (navigator.clipboard?.writeText) {
    return navigator.clipboard.writeText(text);
  }
  return new Promise((resolve, reject) => {
    const area = document.createElement('textarea');
    area.value = text;
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.appendChild(area);
    area.select();
    try {
      const ok = document.execCommand('copy');
      area.remove();
      ok ? resolve() : reject(new Error('copy failed'));
    } catch (exc) {
      area.remove();
      reject(exc);
    }
  });
}

async function copyLink(file) {
  try {
    await copyWithFallback(absoluteUrl(file.url));
    pushToast('下载链接已复制');
  } catch {
    pushToast('复制失败，请手动复制', 'error');
  }
}

function downloadFile(file) {
  const anchor = document.createElement('a');
  anchor.href = file.url;
  anchor.download = file.name;
  anchor.rel = 'noopener';
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
}

function openPreview(file) {
  previewFile.value = file;
}

function closePreview() {
  previewFile.value = null;
}

function onVisibilityChange() {
  if (document.hidden || !autoRefresh.value) return;
  if (!loading.value && !refreshing.value) {
    load({ silent: true });
  }
}

onMounted(() => {
  load();
  startAutoRefresh();
  document.addEventListener('visibilitychange', onVisibilityChange);
});

onBeforeUnmount(() => {
  stopAutoRefresh();
  document.removeEventListener('visibilitychange', onVisibilityChange);
});
</script>

<template>
  <div class="app-shell">
    <header class="app-header">
      <div class="app-header-inner">
        <a class="brand" href="/" aria-label="文件共享首页">
          <span class="brand-mark"><Icon name="send" :size="20" :stroke-width="2" /></span>
          <span class="brand-text">
            <strong>文件共享</strong>
            <small>Chiyuki Agent · File Share</small>
          </span>
        </a>

        <div class="header-actions">
          <span class="status-pill" :class="{ 'is-error': !!error, 'is-busy': refreshing }">
            <span class="status-dot" aria-hidden="true"></span>
            {{ error ? '连接失败' : refreshing ? '同步中' : '服务在线' }}
          </span>
          <button
            type="button"
            class="icon-btn"
            :title="theme === 'dark' ? '切换到浅色模式' : '切换到深色模式'"
            :aria-label="theme === 'dark' ? '切换到浅色模式' : '切换到深色模式'"
            @click="toggleTheme"
          >
            <Icon :name="theme === 'dark' ? 'sun' : 'moon'" :size="19" />
          </button>
          <button
            type="button"
            class="icon-btn"
            :class="{ 'is-on': autoRefresh }"
            :title="autoRefresh ? '自动刷新已开启（每 15 秒）' : '开启自动刷新（每 15 秒）'"
            :aria-label="autoRefresh ? '关闭自动刷新' : '开启自动刷新'"
            :aria-pressed="autoRefresh"
            @click="autoRefresh = !autoRefresh"
          >
            <Icon name="clock" :size="19" />
          </button>
          <button
            type="button"
            class="icon-btn"
            :class="{ spinning: refreshing }"
            title="刷新文件列表"
            aria-label="刷新文件列表"
            @click="load({ silent: true })"
          >
            <Icon name="refresh" :size="19" />
          </button>
        </div>
      </div>
    </header>

    <main class="page">
      <section class="hero">
        <div class="hero-copy">
          <span class="eyebrow"><Icon name="sparkles" :size="14" /> FILE SHARE</span>
          <h1>共享文件</h1>
          <p>模型发送给你的文件都保存在这台机器上，可以随时预览、下载或复制链接。</p>
        </div>
        <div v-if="!showErrorState" class="hero-pills">
          <span class="hero-pill">
            <Icon name="folder" :size="16" />
            {{ formatCount(stats.count) }} 个文件
          </span>
          <span class="hero-pill">
            <Icon name="database" :size="16" />
            {{ formatBytes(stats.total_size) }}
          </span>
        </div>
      </section>

      <MetricGrid v-if="!showErrorState" :stats="stats" />

      <section v-if="showErrorState" class="error-state" role="alert">
        <span class="error-icon">
          <Icon name="alert" :size="30" :stroke-width="1.6" />
        </span>
        <h2>{{ errorIsToken ? '这个文件页需要访问令牌' : '无法连接文件服务' }}</h2>
        <p>{{ errorHint }}</p>
        <form v-if="errorIsToken" class="token-form" @submit.prevent="applyToken">
          <input
            v-model="tokenInput"
            type="password"
            placeholder="粘贴访问令牌…"
            aria-label="访问令牌"
            autocomplete="off"
          />
          <button type="submit" class="btn primary">进入</button>
        </form>
        <div class="empty-actions">
          <button type="button" class="btn tonal" @click="load()">
            <Icon name="refresh" :size="16" /> 重试
          </button>
        </div>
      </section>

      <template v-else>
        <FileToolbar
          v-model:search="search"
          v-model:category="category"
          v-model:sort="sort"
          v-model:view="view"
          :counts="counts"
          :categories="visibleCategories"
        />

        <div class="result-bar">
          <div class="result-copy">
            <Icon name="filter" :size="14" />
            <span v-if="isFiltering">
              筛选结果 <strong>{{ filtered.length }}</strong> / {{ files.length }}
            </span>
            <span v-else>
              共 <strong>{{ files.length }}</strong> 个文件
            </span>
          </div>
          <button v-if="isFiltering" type="button" class="link-btn" @click="resetFilters">
            清除筛选
          </button>
        </div>

        <div v-if="error" class="alert-card" role="alert">
          <span class="alert-icon"><Icon name="alert" :size="20" /></span>
          <div class="alert-copy">
            <strong>刷新失败，正在显示上次结果</strong>
            <p>{{ errorHint }}</p>
          </div>
          <button type="button" class="btn tonal" @click="load()">
            <Icon name="refresh" :size="16" /> 重试
          </button>
        </div>

        <div v-if="loading" class="file-grid" aria-busy="true" aria-label="正在加载">
        <div v-for="index in 8" :key="index" class="skeleton-card">
          <div class="skeleton-media"></div>
          <div class="skeleton-body">
            <span class="skeleton-line line-lg"></span>
            <span class="skeleton-line line-sm"></span>
          </div>
        </div>
      </div>

      <div v-else-if="!filtered.length" class="empty-card">
        <span class="empty-icon">
          <Icon :name="isFiltering ? 'search' : 'inbox'" :size="34" :stroke-width="1.5" />
        </span>
        <h2>{{ isFiltering ? '没有匹配的文件' : '还没有共享文件' }}</h2>
        <p v-if="isFiltering">换个关键词或分类试试。</p>
        <p v-else>
          让模型用 <code>send_file</code> 发一个文件，或执行
          <code>/share &lt;路径&gt;</code>，文件就会出现在这里。
        </p>
        <div class="empty-actions">
          <button v-if="isFiltering" type="button" class="btn tonal" @click="resetFilters">
            清除筛选
          </button>
          <button type="button" class="btn primary" @click="load()">
            <Icon name="refresh" :size="16" /> 刷新
          </button>
        </div>
      </div>

      <div v-else-if="view === 'grid'" class="file-grid">
        <FileCard
          v-for="(file, index) in filtered"
          :key="file.name"
          :file="file"
          :index="index"
          @preview="openPreview"
          @download="downloadFile"
          @copy="copyLink"
        />
      </div>

      <section v-else class="table-card" aria-label="文件列表">
        <div class="table-head">
          <span></span>
          <span>文件名</span>
          <span class="col-size">大小</span>
          <span class="col-date">更新时间</span>
          <span></span>
        </div>
        <FileRow
          v-for="file in filtered"
          :key="file.name"
          :file="file"
          @preview="openPreview"
          @download="downloadFile"
          @copy="copyLink"
        />
      </section>
      </template>

      <footer class="page-footer">
        <span class="footer-brand"><Icon name="send" :size="14" /> Chiyuki Agent · file_share</span>
        <span>文件只保存在本机 · 由独立文件服务提供</span>
      </footer>
    </main>

    <PreviewDialog
      v-if="previewFile"
      :file="previewFile"
      @close="closePreview"
      @download="downloadFile"
      @copy="copyLink"
    />

    <TransitionGroup name="toast" tag="div" class="toast-stack">
      <div v-for="toast in toasts" :key="toast.id" class="toast" :class="`toast--${toast.tone}`">
        <Icon :name="toast.tone === 'error' ? 'alert' : 'check'" :size="16" />
        <span>{{ toast.message }}</span>
      </div>
    </TransitionGroup>
  </div>
</template>
