<template>
  <div class="dialog" :class="{ thinking: !done, player: tone === 'player', narration: tone === 'narration' }" @click.stop="onClick">
    <div class="plate">
      <span class="spark">❖</span>
      <span class="name">{{ speaker }}</span>
      <span class="rule"></span>
      <button
        v-if="voiceReady"
        class="speak"
        :class="{ active: speaking }"
        :title="speaking ? '正在朗读 · 点击停止' : '朗读这一句'"
        @click.stop="onSpeak"
      >
        {{ speaking ? "◼" : ttsBusy ? "…" : "🔊" }}
      </button>
    </div>

    <p v-if="action" class="action">
      <span class="action-spark">✦</span>
      <span class="action-text">{{ action }}</span>
    </p>

    <p ref="textEl" class="text">
      {{ shown }}<span v-if="!done" class="caret">▍</span>
    </p>

    <div class="bottom">
      <span class="hint">{{ hintText }}</span>
      <span v-if="pages.length > 1" class="pager" :title="`第 ${pageIndex + 1} / ${pages.length} 页`">
        {{ pageIndex + 1 }} / {{ pages.length }}
      </span>
      <span class="next" :class="{ show: done }">{{ more ? "›" : "▼" }}</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { audio } from "@/composables/useAudio";
import { useTypewriter } from "@/composables/useTypewriter";
import { splitPages } from "@/pagination";

const props = withDefaults(
  defineProps<{
    text: string;
    speaker?: string;
    /** A stage action shown above the line; it is never spoken aloud. */
    action?: string;
    speed?: number;
    sound?: boolean;
    voiceReady?: boolean;
    speaking?: boolean;
    ttsBusy?: boolean;
    /** ``player`` = the player's own line; ``narration`` = AI scene text. */
    tone?: "heroine" | "player" | "narration";
    /** How many visual lines one page may hold (1~4, default 2). */
    pageLines?: number;
  }>(),
  {
    speaker: "千雪",
    action: "",
    speed: 36,
    sound: true,
    voiceReady: false,
    speaking: false,
    ttsBusy: false,
    tone: "heroine",
    pageLines: 2,
  }
);

const emit = defineEmits<{ advance: []; done: [last: boolean]; speak: [] }>();

const { shown, done, type, finish } = useTypewriter();

const textEl = ref<HTMLElement | null>(null);
const pages = ref<string[]>([]);
const pageIndex = ref(0);
const more = computed(() => pageIndex.value < pages.value.length - 1);
const pageLines = computed(() => Math.max(1, Math.min(4, Number(props.pageLines) || 2)));
const hintText = computed(() => {
  if (!done.value) return "单击可跳过打字";
  return more.value ? "单击继续这一句" : "单击 / 空格 继续";
});

let layoutToken = 0;
let mounted = false;

function typePage() {
  const body = pages.value[pageIndex.value] || "";
  type(
    body,
    props.speed,
    (index) => {
      if (!props.sound) return;
      if (index % 3 !== 0) return;
      audio.typeTick(1180 + Math.random() * 520, 0.012);
    },
    () => emit("done", !more.value)
  );
}

/**
 * Re-split the current line and start typing its first page.
 *
 * Long AI prose used to fill the whole box and push the buttons around; a
 * page-by-page reveal keeps the box readable and gives the player a natural
 * place to click (see :mod:`pagination` for the splitting rules).
 */
async function relayout() {
  const token = (layoutToken += 1);
  await nextTick();
  if (token !== layoutToken) return;
  pages.value = paginate(props.text || "", textEl.value, pageLines.value);
  pageIndex.value = 0;
  typePage();
}

onMounted(() => {
  mounted = true;
  void relayout();
});

watch(
  () => [props.text, props.speed, pageLines.value],
  () => {
    if (mounted) void relayout();
  }
);

function onSpeak() {
  emit("speak");
}

/**
 * One click = finish the typing, then page forward, then advance the scene —
 * the same order every visual novel uses.
 */
function step() {
  if (!done.value) {
    finish();
    audio.playCue("click", { volume: 0.5, maxMs: 110 });
    return;
  }
  if (more.value) {
    pageIndex.value += 1;
    audio.playCue("click", { volume: 0.4, maxMs: 90 });
    typePage();
    return;
  }
  emit("advance");
}

function onClick() {
  step();
}

/* ---------------------------------------------------------------- measuring */
interface Measurer {
  count: (start: number, end: number) => number;
  cleanup: () => void;
}

/**
 * Measure real line breaks with an off-screen clone of the dialogue text.
 *
 * Counting ``getClientRects()`` of a Range over a substring gives the number
 * of visual lines that substring occupies — exact for CJK and mixed text,
 * unlike a characters-per-line guess.
 */
function createMeasurer(el: HTMLElement | null, text: string): Measurer | null {
  if (!el || typeof window === "undefined" || typeof document === "undefined") return null;
  const style = window.getComputedStyle(el);
  const width = Number.parseFloat(style.width);
  if (!Number.isFinite(width) || width <= 20) return null;
  const mirror = document.createElement("div");
  mirror.style.cssText = [
    "position:absolute",
    "left:-10000px",
    "top:0",
    "visibility:hidden",
    "pointer-events:none",
    `width:${width}px`,
    `font-family:${style.fontFamily}`,
    `font-size:${style.fontSize}`,
    `font-weight:${style.fontWeight}`,
    `font-style:${style.fontStyle}`,
    `line-height:${style.lineHeight}`,
    `letter-spacing:${style.letterSpacing === "normal" ? "normal" : style.letterSpacing}`,
    "white-space:pre-wrap",
    "overflow-wrap:break-word",
    "word-break:break-word",
    "margin:0",
    "padding:0",
    "border:0",
  ].join(";");
  const node = document.createTextNode(text);
  mirror.appendChild(node);
  document.body.appendChild(mirror);
  const range = document.createRange();
  const count = (start: number, end: number) => {
    if (end <= start) return 0;
    try {
      range.setStart(node, Math.max(0, start));
      range.setEnd(node, Math.min(text.length, end));
    } catch {
      return Number.MAX_SAFE_INTEGER;
    }
    const rects = range.getClientRects();
    let total = 0;
    let lastTop = Number.NaN;
    for (let index = 0; index < rects.length; index += 1) {
      const rect = rects[index] as DOMRect;
      // A trailing newline produces an empty box; it is not a visible line.
      if (rect.width <= 0) continue;
      if (!Number.isNaN(lastTop) && Math.abs(rect.top - lastTop) < 1) continue;
      total += 1;
      lastTop = rect.top;
    }
    return total;
  };
  return { count, cleanup: () => mirror.remove() };
}

/**
 * Wrap the DOM measurer around {@link splitPages}: create the off-screen clone,
 * split, then always clean it up.
 */
function paginate(text: string, el: HTMLElement | null, maxLines: number): string[] {
  const measurer = createMeasurer(el, text);
  try {
    return splitPages(text, measurer, maxLines);
  } finally {
    measurer?.cleanup();
  }
}

defineExpose({ finish, done, shown, step, pages, pageIndex, more });
</script>

<style scoped>
.dialog {
  position: relative;
  width: min(1180px, 94vw);
  margin: 0 auto;
  padding: 26px clamp(22px, 3.4vw, 46px) 18px;
  border-radius: 24px;
  background:
    linear-gradient(180deg, rgba(13, 18, 34, 0.92), rgba(8, 12, 24, 0.94)),
    radial-gradient(circle at 12% 0%, rgba(255, 183, 209, 0.1), transparent 42%);
  border: 1px solid rgba(240, 209, 154, 0.28);
  box-shadow: 0 30px 80px rgba(0, 0, 0, 0.6), inset 0 1px 0 rgba(255, 255, 255, 0.06);
  backdrop-filter: blur(16px);
  -webkit-backdrop-filter: blur(16px);
  cursor: pointer;
  user-select: none;
  animation: dock-in 0.5s cubic-bezier(0.2, 0.8, 0.2, 1) both;
}

@keyframes dock-in {
  from {
    opacity: 0;
    transform: translateY(18px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

.dialog::before {
  content: "";
  position: absolute;
  inset: 8px;
  border-radius: 18px;
  border: 1px solid rgba(247, 241, 232, 0.06);
  pointer-events: none;
}

.plate {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}

.spark {
  font-size: 10px;
  color: var(--sakura);
  opacity: 0.8;
}

.name {
  font-family: var(--serif);
  font-size: 17px;
  letter-spacing: 0.2em;
  color: var(--gold);
  text-shadow: 0 0 18px rgba(240, 209, 154, 0.28);
}

.rule {
  flex: 1;
  height: 1px;
  background: linear-gradient(90deg, rgba(240, 209, 154, 0.35), transparent);
}

.speak {
  width: 26px;
  height: 26px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 11px;
  color: rgba(247, 241, 232, 0.55);
  border: 1px solid rgba(247, 241, 232, 0.14);
  transition: all 0.2s ease;
}

.speak:hover {
  color: #fff;
  border-color: rgba(255, 183, 209, 0.5);
  background: rgba(255, 183, 209, 0.12);
}

.speak.active {
  color: #2a1020;
  background: linear-gradient(120deg, rgba(255, 123, 168, 0.9), rgba(255, 183, 209, 0.8));
  border-color: transparent;
  box-shadow: 0 0 16px rgba(255, 123, 168, 0.4);
}

.action {
  display: flex;
  align-items: baseline;
  gap: 7px;
  margin: -2px 0 6px;
  font-family: var(--serif);
  font-size: 12.5px;
  line-height: 1.7;
  letter-spacing: 0.06em;
  color: rgba(255, 199, 219, 0.72);
}

.action-spark {
  font-size: 9px;
  color: var(--sakura);
  opacity: 0.75;
}

.action-text {
  font-style: italic;
}

.text {
  margin: 0;
  /* Two lines of breathing room so paging never makes the box jump. */
  min-height: 3.9em;
  font-family: var(--serif);
  font-size: clamp(15.5px, 1.45vw, 19px);
  line-height: 1.95;
  letter-spacing: 0.05em;
  color: #f4eee4;
  text-shadow: 0 1px 12px rgba(0, 0, 0, 0.5);
  white-space: pre-wrap;
  overflow-wrap: break-word;
}

.caret {
  margin-left: 2px;
  color: var(--sakura);
  animation: blink 0.9s steps(2, start) infinite;
}

@keyframes blink {
  50% {
    opacity: 0;
  }
}

.bottom {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 10px;
  height: 16px;
}

.hint {
  font-size: 10.5px;
  letter-spacing: 0.16em;
  color: rgba(247, 241, 232, 0.32);
}

.pager {
  margin-left: auto;
  font-size: 10px;
  letter-spacing: 0.12em;
  color: rgba(240, 209, 154, 0.5);
  font-variant-numeric: tabular-nums;
}

.next {
  font-size: 10px;
  color: var(--sakura);
  opacity: 0;
  transform: translateY(-2px);
  transition: opacity 0.3s ease;
}

.next.show {
  opacity: 1;
  animation: bob 1.5s ease-in-out infinite;
}

@keyframes bob {
  50% {
    transform: translateY(2px);
  }
}

.dialog.thinking .hint {
  color: rgba(255, 183, 209, 0.45);
}

/* The player's own line: pink plate, no name glow of the heroine. */
.dialog.player {
  background:
    linear-gradient(180deg, rgba(28, 16, 30, 0.94), rgba(14, 10, 22, 0.96)),
    radial-gradient(circle at 12% 0%, rgba(255, 183, 209, 0.16), transparent 46%);
  border-color: rgba(255, 183, 209, 0.42);
}

.dialog.player .name {
  color: var(--sakura);
  text-shadow: 0 0 18px rgba(255, 183, 209, 0.35);
}

.dialog.player .rule {
  background: linear-gradient(90deg, rgba(255, 183, 209, 0.4), transparent);
}

.dialog.player .text {
  color: #ffeaf3;
}

/* AI narration: quieter card, the scene rather than the heroine speaking. */
.dialog.narration {
  background:
    linear-gradient(180deg, rgba(12, 16, 28, 0.9), rgba(8, 11, 20, 0.94)),
    radial-gradient(circle at 12% 0%, rgba(240, 209, 154, 0.07), transparent 46%);
  border-color: rgba(240, 209, 154, 0.18);
}

.dialog.narration .name {
  color: rgba(240, 209, 154, 0.7);
  font-size: 14px;
  letter-spacing: 0.3em;
}

.dialog.narration .text {
  color: rgba(243, 237, 227, 0.82);
}

@media (max-width: 760px) {
  .dialog {
    width: 96vw;
    padding: 18px 18px 12px;
    border-radius: 18px;
  }
  .text {
    font-size: 15px;
    line-height: 1.8;
    min-height: 3.6em;
  }
  .hint {
    font-size: 9.5px;
  }
}
</style>
