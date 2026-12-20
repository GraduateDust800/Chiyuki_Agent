<template>
  <div class="overlay" @click.self="$emit('close')">
    <div class="panel gallery">
      <header>
        <div>
          <h2>绘卷回廊</h2>
          <p class="hint">{{ hint }}</p>
        </div>
        <button class="btn ghost small" @click="$emit('close')">关闭</button>
      </header>

      <nav class="tabs">
        <button
          v-for="tab in TABS"
          :key="tab.key"
          class="tab"
          :class="{ on: view === tab.key }"
          @click="view = tab.key"
        >
          {{ tab.label }}<span class="count">{{ countOf(tab.key) }}</span>
        </button>
      </nav>

      <!-- 场景回顾 · 阅读器 -->
      <div v-if="view === 'reader'" class="reader">
        <div class="reader-bar">
          <button class="btn ghost small" @click="view = 'replays'">← 回到列表</button>
          <span class="reader-title">{{ current?.ending_title || current?.story_title || "场景回顾" }}</span>
          <button class="btn ghost small danger" @click="removeCurrent">
            {{ confirmRemove ? "确定删除？" : "删除" }}
          </button>
        </div>
        <div class="reader-body scroll">
          <p v-if="current?.summary" class="summary">{{ current.summary }}</p>
          <template v-for="(chunk, ci) in chunks" :key="ci">
            <div v-if="chunk.image" class="scene-art" :class="{ cg: Boolean(chunk.mark?.cgUrl) }">
              <img :src="chunk.image" alt="" loading="lazy" @click="preview = chunk.image" />
            </div>
            <div v-for="(entry, ei) in chunk.entries" :key="ei" class="row" :class="entry.role">
              <div class="meta">
                <span class="who">{{ entry.role === "user" ? "你" : entry.speaker || current?.character || "她" }}</span>
                <span class="emo" v-if="entry.role === 'assistant' && entry.emotion">{{ emotionLabel(entry.emotion) }}</span>
              </div>
              <p class="say">{{ entry.text }}</p>
            </div>
          </template>
          <p v-if="!chunks.length" class="empty">这段回顾是空白的喵~</p>
        </div>
      </div>

      <!-- 场景回顾 · 列表 -->
      <div v-else-if="view === 'replays'" class="grid runs scroll">
        <article v-for="item in replays" :key="item.id" class="run" @click="open(item)">
          <div
            class="cover"
            :class="{ 'has-cg': item.cover }"
            :style="item.cover ? { backgroundImage: `url('${item.cover}')` } : {}"
          >
            <span class="seal">終</span>
          </div>
          <div class="run-body">
            <h3>{{ item.ending_title || "未命名的结局" }}</h3>
            <p class="preview">{{ item.preview || "（空白的一段）" }}</p>
            <div class="run-foot">
              <span>{{ prettyTime(item.ended_at) }}</span>
              <span>第 {{ item.line }} 幕</span>
              <span>好感 {{ item.affection }}</span>
              <span>{{ item.lines }} 句</span>
              <span v-if="item.lines">{{ Math.max(1, Math.round(item.elapsed / 60)) }} 分钟</span>
            </div>
          </div>
        </article>
        <p v-if="!replays.length" class="empty">
          还没有收束过的故事喵~ 走到结局、或点「结局」手动收束后，整段剧情会连同场景一起收进这里。
        </p>
      </div>

      <!-- 立绘 / CG / 背景 -->
      <div v-else class="grid scroll" :class="view">
        <button
          v-for="item in images"
          :key="item.name"
          class="thumb"
          @click="preview = item.url"
        >
          <img :src="item.url" :alt="item.name" loading="lazy" />
        </button>
        <p v-if="!images.length" class="empty">{{ emptyText }}</p>
      </div>
    </div>

    <transition name="fade">
      <div v-if="preview" class="lightbox" @click="preview = ''">
        <img :src="preview" alt="preview" />
      </div>
    </transition>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { api } from "@/api";
import { emotionLabel } from "@/emotion";
import type {
  GalleryItem,
  GalleryTab,
  HistoryEntry,
  ReplayRun,
  ReplaySummary,
  SceneMark,
} from "@/types";

type View = GalleryTab | "reader";

const TABS: { key: GalleryTab; label: string }[] = [
  { key: "sprite", label: "立绘" },
  { key: "cg", label: "CG" },
  { key: "bg", label: "背景" },
  { key: "replays", label: "场景回顾" },
];

const props = defineProps<{
  storyId: string;
  /** The bootstrap listing, shown until the full one has loaded. */
  initial?: GalleryItem[];
  initialTab?: GalleryTab;
}>();
defineEmits<{ close: [] }>();

const view = ref<View>(props.initialTab || "sprite");
const items = ref<GalleryItem[]>(props.initial || []);
const replays = ref<ReplaySummary[]>([]);
const current = ref<ReplayRun | null>(null);
const preview = ref("");
const confirmRemove = ref(false);

/** Older backends list pictures without ``kind``; the file prefix says it. */
function kindOf(item: GalleryItem): GalleryTab {
  if (item.kind) return item.kind;
  const name = String(item.name || "").toLowerCase();
  if (name.startsWith("sprite_")) return "sprite";
  if (name.startsWith("cg_")) return "cg";
  return "bg";
}

const images = computed(() =>
  view.value === "replays" || view.value === "reader"
    ? []
    : items.value.filter((item) => kindOf(item) === view.value)
);

function countOf(tab: GalleryTab): number {
  if (tab === "replays") return replays.value.length;
  return items.value.filter((item) => kindOf(item) === tab).length;
}

const hint = computed(() => {
  if (view.value === "replays") return "每一段走到结局的故事，都按场景原样收在这里";
  if (view.value === "reader") {
    return current.value
      ? `${current.value.story_title || ""} · ${prettyTime(current.value.ended_at)}`
      : "";
  }
  const label = TABS.find((tab) => tab.key === view.value)?.label || "";
  return `image_gen 为这部绘卷画下的${label} · ${images.value.length} 张`;
});

const emptyText = computed(() => {
  if (view.value === "sprite") return "还没有画出任何立绘喵~";
  if (view.value === "cg") return "还没有画下任何 CG 喵~";
  return "还没有画下任何背景喵~";
});

/**
 * The log split into scenes: each chunk starts where its picture changed and
 * runs until the next change. A scene whose picture is missing (still being
 * drawn, or trimmed since) shows what was on screen before it.
 */
const chunks = computed(() => {
  const run = current.value;
  if (!run) return [];
  const history = (run.history || []) as HistoryEntry[];
  const marks = (run.scenes || [])
    .filter((mark) => mark && Number.isFinite(mark.at))
    .sort((a, b) => a.at - b.at);
  const starts = marks.map((mark) => Math.min(history.length, Math.max(0, mark.at)));
  const out: { mark: SceneMark | null; entries: HistoryEntry[]; image: string }[] = [];
  let lastImage = "";
  const push = (mark: SceneMark | null, entries: HistoryEntry[]) => {
    if (!entries.length) return;
    const image = String(mark?.cgUrl || mark?.bgUrl || lastImage);
    if (image) lastImage = image;
    out.push({ mark, entries, image });
  };
  const first = starts.length ? starts[0] : history.length;
  push(marks[0] || null, history.slice(0, first));
  for (let index = 0; index < marks.length; index += 1) {
    const end = index + 1 < starts.length ? starts[index + 1] : history.length;
    push(marks[index], history.slice(starts[index], end));
  }
  return out;
});

async function refresh() {
  const [pics, runs] = await Promise.allSettled([api.gallery(), api.replays(props.storyId)]);
  if (pics.status === "fulfilled") items.value = pics.value.items || [];
  if (runs.status === "fulfilled") replays.value = runs.value.replays || [];
}

async function open(item: ReplaySummary) {
  try {
    const res = await api.replay(props.storyId, item.id);
    current.value = res.replay;
    confirmRemove.value = false;
    view.value = "reader";
  } catch {
    /* the list stays; nothing to read */
  }
}

async function removeCurrent() {
  const run = current.value;
  if (!run) return;
  if (!confirmRemove.value) {
    confirmRemove.value = true;
    return;
  }
  try {
    const res = await api.deleteReplay(props.storyId, run.id);
    replays.value = res.replays || [];
  } catch {
    /* keep it on failure */
  }
  confirmRemove.value = false;
  current.value = null;
  view.value = "replays";
}

function prettyTime(value?: string): string {
  if (!value) return "";
  const date = new Date(value.replace(/(\+|\-)(\d{2})(\d{2})$/, "$1$2:$3"));
  if (Number.isNaN(date.getTime())) return value.slice(0, 16).replace("T", " ");
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(
    date.getHours()
  )}:${pad(date.getMinutes())}`;
}

onMounted(() => void refresh());
watch(() => props.storyId, () => void refresh());
</script>

<style scoped>
.gallery {
  width: min(960px, 94vw);
  height: min(86vh, 860px);
  display: flex;
  flex-direction: column;
  padding: 22px 24px 20px;
}

header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding-bottom: 14px;
  border-bottom: 1px solid rgba(240, 209, 154, 0.16);
}

h2 {
  margin: 0;
  font-family: var(--serif);
  font-size: 20px;
  font-weight: 500;
  letter-spacing: 0.2em;
  color: var(--gold);
}

header .hint {
  margin: 6px 0 0;
}

/* ------------------------------------------------------------------ tabs */
.tabs {
  display: flex;
  gap: 4px;
  margin-top: 14px;
  padding: 4px;
  border-radius: 999px;
  background: rgba(8, 12, 24, 0.45);
  border: 1px solid rgba(240, 209, 154, 0.14);
}

.tab {
  flex: 1;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 9px 12px;
  border-radius: 999px;
  font-family: var(--serif);
  font-size: 13.5px;
  letter-spacing: 0.14em;
  color: rgba(247, 241, 232, 0.6);
  transition: background 0.2s ease, color 0.2s ease;
}

.tab:hover {
  color: #fff;
}

.tab.on {
  background: linear-gradient(120deg, rgba(255, 123, 168, 0.32), rgba(255, 183, 209, 0.18));
  color: #fff;
  box-shadow: inset 0 0 0 1px rgba(255, 183, 209, 0.35);
}

.count {
  font-size: 10px;
  letter-spacing: 0.04em;
  color: var(--gold);
  opacity: 0.75;
  font-variant-numeric: tabular-nums;
}

/* ------------------------------------------------------------- pictures */
.grid {
  margin-top: 16px;
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: 10px;
  padding-right: 6px;
  padding-bottom: 6px;
}

.grid.sprite {
  grid-template-columns: repeat(auto-fill, minmax(140px, 1fr));
}

.grid.sprite .thumb {
  aspect-ratio: 3 / 4;
}

.grid.sprite .thumb img {
  object-fit: contain;
  background: radial-gradient(circle at 50% 30%, #2a1f3a, #0b1020 75%);
}

.thumb {
  position: relative;
  aspect-ratio: 16 / 10;
  border-radius: 12px;
  overflow: hidden;
  border: 1px solid rgba(240, 209, 154, 0.18);
  padding: 0;
  transition: transform 0.2s ease, border-color 0.2s ease;
}

.thumb:hover {
  transform: translateY(-2px);
  border-color: rgba(255, 183, 209, 0.55);
}

.thumb img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.empty {
  grid-column: 1 / -1;
  text-align: center;
  color: var(--faint);
  padding: 50px 24px;
  font-size: 13px;
  line-height: 1.8;
}

/* ------------------------------------------------------- runs (回顾) list */
.grid.runs {
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  grid-auto-rows: min-content;
}

.run {
  display: flex;
  gap: 14px;
  padding: 12px;
  border-radius: 14px;
  border: 1px solid rgba(255, 255, 255, 0.07);
  background: rgba(255, 255, 255, 0.025);
  cursor: pointer;
  transition: border-color 0.2s ease, background 0.2s ease, transform 0.2s ease;
}

.run:hover {
  border-color: rgba(255, 183, 209, 0.45);
  background: rgba(255, 183, 209, 0.06);
  transform: translateY(-1px);
}

.cover {
  flex: 0 0 84px;
  width: 84px;
  height: 84px;
  border-radius: 12px;
  background: linear-gradient(160deg, #2b1a33 0%, #5a2f45 55%, #8a4a52 100%);
  background-size: cover;
  background-position: center;
  border: 1px solid rgba(240, 209, 154, 0.22);
  display: flex;
  align-items: center;
  justify-content: center;
}

.cover .seal {
  font-family: var(--serif);
  font-size: 22px;
  color: var(--gold);
  opacity: 0.55;
  text-shadow: 0 2px 12px rgba(0, 0, 0, 0.8);
}

.cover.has-cg .seal {
  opacity: 0.9;
}

.run-body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.run-body h3 {
  margin: 2px 0 0;
  font-family: var(--serif);
  font-size: 14.5px;
  font-weight: 500;
  letter-spacing: 0.1em;
  color: rgba(247, 241, 232, 0.95);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.preview {
  margin: 6px 0 8px;
  flex: 1;
  font-family: var(--serif);
  font-size: 12px;
  line-height: 1.7;
  color: rgba(247, 241, 232, 0.62);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.run-foot {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 10px;
  font-size: 9.5px;
  letter-spacing: 0.08em;
  color: rgba(247, 241, 232, 0.38);
  font-variant-numeric: tabular-nums;
}

/* --------------------------------------------------------- runs (回顾) reader */
.reader {
  margin-top: 14px;
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.reader-bar {
  display: flex;
  align-items: center;
  gap: 12px;
  padding-bottom: 10px;
}

.reader-title {
  flex: 1;
  text-align: center;
  font-family: var(--serif);
  font-size: 15px;
  letter-spacing: 0.2em;
  color: var(--gold);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.danger:hover {
  border-color: rgba(255, 120, 140, 0.6);
  color: #ffb0b8;
}

.reader-body {
  flex: 1;
  min-height: 0;
  padding-right: 8px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.summary {
  margin: 0;
  padding: 12px 16px;
  border-radius: 12px;
  border: 1px dashed rgba(240, 209, 154, 0.3);
  font-family: var(--serif);
  font-size: 12.5px;
  line-height: 1.85;
  color: rgba(240, 209, 154, 0.85);
}

.scene-art {
  margin: 8px 0 2px;
  border-radius: 14px;
  overflow: hidden;
  border: 1px solid rgba(240, 209, 154, 0.22);
  box-shadow: 0 18px 50px rgba(0, 0, 0, 0.45);
}

.scene-art.cg {
  border-color: rgba(255, 183, 209, 0.4);
}

.scene-art img {
  width: 100%;
  max-height: 300px;
  object-fit: cover;
  display: block;
  cursor: zoom-in;
}

.row {
  padding: 10px 14px;
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.03);
  border-left: 2px solid rgba(240, 209, 154, 0.35);
}

.row.user {
  border-left-color: rgba(255, 183, 209, 0.6);
  background: rgba(255, 183, 209, 0.07);
}

.meta {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 5px;
}

.who {
  font-size: 10.5px;
  letter-spacing: 0.16em;
  color: var(--gold);
}

.row.user .who {
  color: var(--sakura);
}

.emo {
  font-size: 9px;
  letter-spacing: 0.1em;
  color: rgba(247, 241, 232, 0.3);
}

.say {
  margin: 0;
  font-family: var(--serif);
  font-size: 14px;
  line-height: 1.85;
  color: rgba(247, 241, 232, 0.9);
  white-space: pre-wrap;
}

/* --------------------------------------------------------------- lightbox */
.lightbox {
  position: fixed;
  inset: 0;
  z-index: 80;
  background: rgba(3, 5, 10, 0.9);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 4vh 4vw;
  cursor: zoom-out;
}

.lightbox img {
  max-width: 100%;
  max-height: 100%;
  border-radius: 12px;
  box-shadow: 0 30px 90px rgba(0, 0, 0, 0.7);
}

@media (max-width: 640px) {
  .tabs {
    flex-wrap: wrap;
    border-radius: 16px;
  }
  .tab {
    flex: 1 1 45%;
  }
  .grid.runs {
    grid-template-columns: 1fr;
  }
}
</style>
