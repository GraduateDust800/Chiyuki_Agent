<template>
  <div class="title-screen">
    <div class="bg" :style="bgStyle"></div>
    <div class="veil"></div>
    <div class="petals" aria-hidden="true">
      <span
        v-for="p in petals"
        :key="p.id"
        class="petal"
        :style="{
          left: p.left + '%',
          width: p.size + 'px',
          height: p.size * 0.7 + 'px',
          animationDuration: p.duration + 's',
          animationDelay: p.delay + 's',
          opacity: p.opacity,
        }"
      ></span>
    </div>

    <div class="corner top-left"></div>
    <div class="corner top-right"></div>
    <div class="corner bottom-left"></div>
    <div class="corner bottom-right"></div>

    <div class="content">
      <div class="eyebrow">
        <span class="line"></span>
        <span>{{ character }}</span>
        <span class="line short"></span>
      </div>

      <h1>{{ title }}</h1>
      <p class="subtitle">{{ subtitle }}</p>

      <div class="menu">
        <button
          v-for="item in items"
          :key="item.key"
          class="menu-item"
          :class="{ disabled: item.disabled }"
          :disabled="item.disabled"
          @mouseenter="hover"
          @click="choose(item.key)"
        >
          <span class="marker">◆</span>
          <span class="label">{{ item.label }}</span>
          <span class="en">{{ item.en }}</span>
          <span class="badge" v-if="item.badge">{{ item.badge }}</span>
        </button>
      </div>

      <div class="footnote">
        <span class="mode">{{ audioMode }}</span>
        <span v-if="voiceMode" class="mode">{{ voiceMode }}</span>
        <span v-if="drawReady" class="mode">自动绘图 · {{ drawModel || '就绪' }}</span>
      </div>
    </div>

    <div class="side">
      <div class="vertical">{{ title }}</div>
      <button class="mute" @click.stop="toggleMute" :title="muted ? '取消静音' : '静音'">
        {{ muted ? "🔇" : "🔊" }}
      </button>
    </div>

    <div class="last" v-if="lastSave">
      <span class="hint">上次进度</span>
      <span class="last-text">{{ lastSave.preview || "（空白的一段）" }}</span>
      <span class="hint">{{ prettyTime(lastSave.updated_at) }}</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted } from "vue";
import { audio } from "@/composables/useAudio";
import type { SaveSummary, StorySummary } from "@/types";

const props = defineProps<{
  title: string;
  subtitle: string;
  character: string;
  bgUrl?: string;
  audioMode?: string;
  drawReady?: boolean;
  drawModel?: string;
  saveCount: number;
  lastSave?: SaveSummary | null;
  stories?: StorySummary[];
  voiceMode?: string;
}>();

const emit = defineEmits<{
  start: [];
  continue: [];
  load: [];
  settings: [];
  about: [];
  gallery: [];
  stories: [];
}>();

const items = computed(() => [
  { key: "start", label: "开始游戏", en: "NEW GAME" },
  {
    key: "continue",
    label: "继续游戏",
    en: "CONTINUE",
    disabled: !props.lastSave,
    badge: props.lastSave ? "自动存档" : "无记录",
  },
  { key: "load", label: "读取存档", en: "LOAD", badge: `${props.saveCount} 个` },
  {
    key: "stories",
    label: "物语选择",
    en: "STORY",
    badge: `${props.stories?.length ?? 0} 个`,
  },
  { key: "gallery", label: "绘卷回廊", en: "GALLERY" },
  { key: "settings", label: "设置", en: "SETTINGS" },
  { key: "about", label: "关于", en: "ABOUT" },
]);

const petals = Array.from({ length: 26 }, (_, i) => ({
  id: i,
  left: Math.random() * 100,
  size: 6 + Math.random() * 10,
  duration: 12 + Math.random() * 12,
  delay: -Math.random() * 20,
  opacity: 0.25 + Math.random() * 0.45,
}));

const bgStyle = computed(() =>
  props.bgUrl
    ? { backgroundImage: `url("${props.bgUrl}")` }
    : { backgroundImage: "radial-gradient(circle at 30% 20%, #3a2445, #0d1020 65%)" }
);

const muted = computed(() => audio.state.muted);

function hover() {
  if (!audio.state.muted) audio.playCue("hover");
}

function choose(key: string) {
  audio.playCue("click");
  if (key === "start") emit("start");
  if (key === "continue") emit("continue");
  if (key === "load") emit("load");
  if (key === "stories") emit("stories");
  if (key === "settings") emit("settings");
  if (key === "about") emit("about");
  if (key === "gallery") emit("gallery");
}

function toggleMute() {
  audio.toggleMute();
}

function prettyTime(value: string): string {
  if (!value) return "";
  const date = new Date(value.replace(/(\+|\-)(\d{2})(\d{2})$/, "$1$2:$3"));
  if (Number.isNaN(date.getTime())) return value.slice(0, 16).replace("T", " ");
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(
    date.getHours()
  )}:${pad(date.getMinutes())}`;
}

const onKey = (event: KeyboardEvent) => {
  if (event.key === "Enter") choose(isDisabledContinue() ? "start" : "continue");
  if (event.key.toLowerCase() === "m") toggleMute();
};

function isDisabledContinue() {
  return !props.lastSave;
}

onMounted(() => window.addEventListener("keydown", onKey));
onUnmounted(() => window.removeEventListener("keydown", onKey));
</script>

<style scoped>
.title-screen {
  position: fixed;
  inset: 0;
  overflow: hidden;
  background: #060a14;
}

.bg {
  position: absolute;
  inset: -3%;
  background-size: cover;
  background-position: center;
  animation: kenburns 34s ease-in-out infinite alternate;
  filter: saturate(0.95) brightness(0.82);
}

@keyframes kenburns {
  from {
    transform: scale(1.02) translate3d(0, 0, 0);
  }
  to {
    transform: scale(1.12) translate3d(-1.2%, -1.4%, 0);
  }
}

.veil {
  position: absolute;
  inset: 0;
  background:
    linear-gradient(100deg, rgba(5, 8, 16, 0.9) 0%, rgba(5, 8, 16, 0.55) 42%, rgba(5, 8, 16, 0.2) 70%, rgba(5, 8, 16, 0.6) 100%),
    radial-gradient(circle at 24% 60%, rgba(255, 154, 190, 0.14), transparent 45%),
    linear-gradient(0deg, rgba(4, 7, 14, 0.92), transparent 40%);
}

.corner {
  position: absolute;
  width: 46px;
  height: 46px;
  border-color: rgba(240, 209, 154, 0.45);
  border-style: solid;
  border-width: 0;
  pointer-events: none;
}

.corner.top-left {
  top: 26px;
  left: 26px;
  border-top-width: 1px;
  border-left-width: 1px;
}

.corner.top-right {
  top: 26px;
  right: 26px;
  border-top-width: 1px;
  border-right-width: 1px;
}

.corner.bottom-left {
  bottom: 26px;
  left: 26px;
  border-bottom-width: 1px;
  border-left-width: 1px;
}

.corner.bottom-right {
  bottom: 26px;
  right: 26px;
  border-bottom-width: 1px;
  border-right-width: 1px;
}

.content {
  position: relative;
  z-index: 5;
  height: 100%;
  padding: clamp(40px, 9vh, 110px) clamp(32px, 8vw, 130px);
  display: flex;
  flex-direction: column;
  justify-content: center;
  max-width: 900px;
}

.eyebrow {
  display: flex;
  align-items: center;
  gap: 12px;
  font-size: 11px;
  letter-spacing: 0.42em;
  color: var(--gold);
  text-transform: uppercase;
  margin-bottom: 18px;
  opacity: 0.9;
}

.line {
  width: 40px;
  height: 1px;
  background: linear-gradient(90deg, var(--gold), transparent);
}

.line.short {
  width: 18px;
}

h1 {
  margin: 0;
  font-family: var(--serif);
  font-size: clamp(32px, 4.4vw, 58px);
  font-weight: 600;
  letter-spacing: 0.1em;
  line-height: 1.22;
  color: #fff8f1;
  text-shadow: 0 6px 30px rgba(255, 140, 180, 0.28), 0 2px 6px rgba(0, 0, 0, 0.6);
}

.subtitle {
  margin: 16px 0 38px;
  font-family: var(--serif);
  font-size: clamp(13px, 1.4vw, 16px);
  letter-spacing: 0.16em;
  color: rgba(247, 241, 232, 0.66);
}

.menu {
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: min(360px, 82vw);
}

.menu-item {
  display: grid;
  grid-template-columns: 18px 1fr auto auto;
  align-items: center;
  gap: 12px;
  padding: 11px 14px 11px 4px;
  border-radius: 10px;
  text-align: left;
  transition: background 0.2s ease, padding 0.2s ease;
}

.menu-item:hover:not(.disabled) {
  background: rgba(255, 183, 209, 0.08);
  padding-left: 10px;
}

.menu-item:hover:not(.disabled) .label {
  color: #fff;
  text-shadow: 0 0 18px rgba(255, 183, 209, 0.55);
}

.menu-item:hover:not(.disabled) .marker {
  opacity: 1;
  transform: translateX(2px) rotate(0deg);
}

.menu-item.disabled {
  opacity: 0.36;
  cursor: not-allowed;
}

.marker {
  font-size: 9px;
  color: var(--sakura);
  opacity: 0.25;
  transform: rotate(-18deg);
  transition: all 0.2s ease;
}

.label {
  font-family: var(--serif);
  font-size: 17px;
  letter-spacing: 0.14em;
  color: rgba(247, 241, 232, 0.9);
  transition: color 0.2s ease;
}

.en {
  font-size: 9px;
  letter-spacing: 0.24em;
  color: rgba(247, 241, 232, 0.28);
}

.badge {
  font-size: 9.5px;
  letter-spacing: 0.1em;
  color: var(--gold);
  opacity: 0.7;
  border: 1px solid rgba(240, 209, 154, 0.22);
  padding: 2px 7px;
  border-radius: 99px;
}

.footnote {
  display: flex;
  gap: 16px;
  margin-top: 42px;
  font-size: 10px;
  letter-spacing: 0.2em;
  color: rgba(247, 241, 232, 0.35);
}

.mode {
  padding: 4px 10px;
  border: 1px solid rgba(247, 241, 232, 0.12);
  border-radius: 99px;
}

.side {
  position: absolute;
  right: clamp(16px, 3vw, 46px);
  top: 50%;
  transform: translateY(-50%);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 18px;
  z-index: 6;
}

.vertical {
  writing-mode: vertical-rl;
  font-family: var(--serif);
  font-size: 13px;
  letter-spacing: 0.5em;
  color: rgba(247, 241, 232, 0.3);
  white-space: nowrap;
  line-height: 1;
}

.mute {
  width: 40px;
  height: 40px;
  border-radius: 50%;
  border: 1px solid var(--line);
  background: rgba(8, 12, 24, 0.5);
  font-size: 15px;
  transition: background 0.2s ease;
}

.mute:hover {
  background: rgba(255, 183, 209, 0.16);
}

.last {
  position: absolute;
  left: clamp(32px, 9vw, 150px);
  bottom: 34px;
  display: flex;
  align-items: center;
  gap: 12px;
  font-size: 11px;
  z-index: 6;
}

.last-text {
  max-width: 320px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: rgba(247, 241, 232, 0.6);
  font-family: var(--serif);
}

.petals {
  position: absolute;
  inset: 0;
  pointer-events: none;
  z-index: 3;
}

.petal {
  position: absolute;
  top: -8vh;
  border-radius: 60% 40% 55% 45% / 55% 55% 45% 45%;
  background: linear-gradient(140deg, #ffd9e6, #ff9fc1);
  animation-name: fall;
  animation-timing-function: linear;
  animation-iteration-count: infinite;
  filter: drop-shadow(0 0 5px rgba(255, 160, 195, 0.3));
}

@keyframes fall {
  0% {
    transform: translate3d(0, -10vh, 0) rotate(0deg);
  }
  100% {
    transform: translate3d(8vw, 112vh, 0) rotate(340deg);
  }
}

@media (max-width: 760px) {
  .content {
    padding: 64px 26px;
    justify-content: center;
  }
  .menu {
    width: 100%;
  }
  .menu-item {
    grid-template-columns: 16px 1fr auto;
  }
  .en {
    display: none;
  }
  .footnote {
    flex-direction: column;
    align-items: flex-start;
    gap: 7px;
    margin-top: 26px;
  }
  .mode {
    font-size: 9px;
    padding: 3px 8px;
  }
  .side {
    display: none;
  }
  .last {
    left: 26px;
    right: 26px;
    bottom: 20px;
  }
  .last-text {
    max-width: 46vw;
  }
}
</style>
