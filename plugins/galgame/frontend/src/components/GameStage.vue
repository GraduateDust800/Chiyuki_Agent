<template>
  <div class="stage" @click.self="onStageClick">
    <!-- 背景 -->
    <transition name="bg-fade">
      <div
        v-if="state.bgUrl"
        :key="state.bgUrl"
        class="bg"
        :style="{ backgroundImage: `url('${state.bgUrl}')` }"
      ></div>
    </transition>
    <div v-if="!state.bgUrl" class="bg fallback" :style="{ backgroundImage: gradient(state.bgKey || 'scene') }"></div>
    <div class="vignette"></div>
    <div class="grain"></div>

    <!-- HUD -->
    <header class="hud">
      <div class="left">
        <span class="chapter">{{ boot.story.title }}</span>
        <span class="sep">/</span>
        <span class="line">第 {{ state.line }} 幕</span>
        <span v-if="state.bgLoading" class="drawing"><i></i>背景绘制中</span>
      </div>

      <div class="right">
        <div v-if="settings.show_affection" class="affection" :title="`好感度 ${state.affection} / ${maxAffection}`">
          <span class="heart">♥</span>
          <span class="bar"><i :style="{ width: affectionPct + '%' }"></i></span>
          <span class="num">{{ state.affection }}</span>
        </div>
        <button class="tool" title="对话记录 (L)" @click.stop="panel = 'log'">记录</button>
        <button class="tool" title="存档 (S)" @click.stop="panel = 'saves'">存档</button>
        <button class="tool" title="设置" @click.stop="emit('settings')">设置</button>
        <button class="tool icon" :title="audio.state.muted ? '取消静音 (M)' : '静音 (M)'" @click.stop="toggleMute">
          {{ audio.state.muted ? "🔇" : "🔊" }}
        </button>
        <button class="tool" title="回到标题" @click.stop="confirmExit">标题</button>
      </div>
    </header>

    <!-- 立绘 -->
    <SpriteCard
      v-if="state.node && state.node.type !== 'end'"
      :url="spriteUrl"
      :emotion="state.spriteEmotion"
      :loading="state.spriteLoading"
      :name="boot.character.name"
      :gradient="'linear-gradient(160deg,#2b1a33 0%,#5a2f45 55%,#8a4a52 100%)'"
    />

    <!-- 底部 -->
    <footer v-if="!state.ending" class="dock" :class="{ 'has-bust': hasBust }" @click.stop>
      <!-- 玩家自己刚说出的话：先看她/他，再让对方回应 -->
      <DialogBox
        v-if="state.playerLine"
        ref="playerRef"
        class="player-beat"
        :text="state.playerLine.text"
        :speaker="state.playerLine.speaker"
        :speed="Math.max(28, settings.text_speed)"
        :sound="false"
        :tone="'player'"
        :voice-ready="false"
        @advance="advance"
        @done="onPlayerTyped"
      />

      <ChoicePanel
        v-else-if="state.node && state.node.type === 'choice' && (state.choices.length || state.node.allow_custom)"
        :prompt="state.node.text"
        :options="state.choices"
        :allow-custom="state.node.allow_custom && state.branchEnabled"
        :hint="state.node.custom_hint"
        :placeholder="state.node.custom_placeholder"
        :busy="state.branching"
        :can-suggest="state.suggestEnabled"
        :suggestions="state.suggestions"
        :suggest-busy="state.suggestBusy"
        @pick="onPick"
        @custom="submitCustom"
        @suggest="onSuggest"
      />

      <FreePanel
        v-else-if="state.node && state.node.type === 'free'"
        :node="state.node"
        :entries="freeEntries"
        :busy="state.freeBusy"
        :turns="state.freeTurns"
        :max-turns="state.node.max_turns || 3"
        :speaker="boot.character.display_name"
        :can-suggest="state.suggestEnabled"
        :suggestions="state.suggestions"
        :suggest-busy="state.suggestBusy"
        @submit="submitFree"
        @leave="leaveFree"
        @suggest="onSuggest"
      />

      <DialogBox
        v-else-if="state.node"
        ref="dialogRef"
        :text="state.node.text"
        :speaker="state.node.speaker || boot.character.display_name"
        :speed="settings.text_speed"
        :voice-ready="state.ttsAvailable && canSpeak"
        :speaking="audio.state.speaking"
        :tts-busy="state.ttsBusy"
        @advance="advance"
        @done="onTyped"
        @speak="onSpeak"
      />
    </footer>

    <!-- 自动/快进 -->
    <div class="modes" @click.stop>
      <button
        class="mode-btn"
        :class="{ on: autoMode }"
        title="自动播放"
        @click="toggleAuto"
      >
        <span class="tick" v-if="autoMode"></span>自动
      </button>
      <button
        class="mode-btn"
        :class="{ on: skipMode }"
        title="快进"
        @click="toggleSkip"
      >
        <span class="tick" v-if="skipMode"></span>快进
      </button>
      <button
        v-if="state.ttsAvailable"
        class="mode-btn"
        :class="{ on: state.ttsOn }"
        :title="state.ttsOn ? '关闭自动朗读' : '开启自动朗读'"
        @click="toggleTts"
      >
        <span class="tick" v-if="state.ttsOn"></span>朗读
      </button>
    </div>

    <transition name="fade">
      <div v-if="state.branching" class="branching">
        <span class="dots"><i></i><i></i><i></i></span>
        剧情正在展开…
      </div>
    </transition>

    <!-- 对话记录 -->
    <BacklogPanel v-if="panel === 'log'" :entries="state.history" @close="panel = ''" />

    <!-- 存档 -->
    <SavePanel
      v-if="panel === 'saves'"
      mode="save"
      :saves="saves"
      @close="panel = ''"
      @save="onSave"
      @delete="onDelete"
    />

    <!-- 结局 -->
    <transition name="fade">
      <div v-if="state.ending" class="ending">
        <div class="ending-card">
          <div class="seal">終</div>
          <h2>{{ boot.story.title }} · 完</h2>
          <p class="ending-text">{{ state.node?.text }}</p>
          <div class="ending-actions">
            <button class="btn primary" @click="emit('exit')">回到标题</button>
            <button class="btn ghost" @click="replay">再读一遍</button>
            <button class="btn ghost" @click="panel = 'gallery'">绘卷回廊</button>
          </div>
        </div>
      </div>
    </transition>

    <GalleryPanel
      v-if="panel === 'gallery'"
      :items="boot.gallery"
      @close="panel = ''"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import DialogBox from "./DialogBox.vue";
import ChoicePanel from "./ChoicePanel.vue";
import FreePanel from "./FreePanel.vue";
import SpriteCard from "./SpriteCard.vue";
import BacklogPanel from "./BacklogPanel.vue";
import SavePanel from "./SavePanel.vue";
import GalleryPanel from "./GalleryPanel.vue";
import { audio } from "@/composables/useAudio";
import { gradientFor } from "@/composables/useGame";
import type { Game } from "@/composables/useGame";
import type { Bootstrap, BootSettings, StoryOption } from "@/types";

const props = defineProps<{
  game: any;
  boot: Bootstrap;
  settings: BootSettings;
  saves: Bootstrap["saves"];
}>();

const emit = defineEmits<{
  exit: [];
  settings: [];
  "save-list": [list: Bootstrap["saves"]];
}>();

const game = props.game as Game;
const state = game.state;
const gradient = gradientFor;
const dialogRef = ref<InstanceType<typeof DialogBox> | null>(null);
const playerRef = ref<InstanceType<typeof DialogBox> | null>(null);
const panel = ref("");
const autoMode = ref(false);
const skipMode = ref(false);

const maxAffection = computed(() => props.boot.story.affection_max || 20);
const affectionPct = computed(() =>
  Math.max(0, Math.min(100, (state.affection / maxAffection.value) * 100))
);

const spriteUrl = computed(() => {
  const emotion = state.spriteEmotion || "normal";
  return state.sprites[emotion] || state.spriteUrl || "";
});

/** The bust lives in the dialog's bottom-left corner; the box makes room for her. */
const hasBust = computed(() => !!state.node && state.node.type !== "end");

const canSpeak = computed(() => {
  const speaker = String(state.node?.speaker || "").trim();
  if (!speaker) return true;
  return [props.boot.character.display_name, props.boot.character.name]
    .filter(Boolean)
    .includes(speaker);
});

const freeEntries = computed(() => state.history.slice(-10));

let autoTimer: number | null = null;
let skipTimer: number | null = null;

function clearTimers() {
  if (autoTimer) window.clearTimeout(autoTimer);
  if (skipTimer) window.clearTimeout(skipTimer);
  autoTimer = null;
  skipTimer = null;
}

function typing() {
  return dialogRef.value && !dialogRef.value.done;
}

function advance() {
  if (panel.value) return;
  if (state.playerLine) {
    game.advance();
    return;
  }
  if (!state.node) return;
  if (state.node.type === "choice" || state.node.type === "free") return;
  if (state.node.type === "end") return;
  audio.playCue("click", { volume: 0.35, maxMs: 90 });
  game.advance();
}

function onTyped() {
  if (skipMode.value && state.node?.type !== "choice" && state.node?.type !== "free") {
    skipTimer = window.setTimeout(advance, 90);
    return;
  }
  if (autoMode.value && state.node?.type !== "choice" && state.node?.type !== "free") {
    autoTimer = window.setTimeout(advance, Math.max(300, props.settings.auto_delay * 1000));
  }
}

/** Skip/auto also carry the player's own line forward. */
function onPlayerTyped() {
  if (skipMode.value) {
    skipTimer = window.setTimeout(advance, 120);
    return;
  }
  if (autoMode.value) {
    autoTimer = window.setTimeout(advance, Math.max(320, props.settings.auto_delay * 1000));
  }
}

function onStageClick() {
  if (panel.value) return;
  if (state.ending) return;
  if (state.playerLine) {
    if (playerRef.value && !playerRef.value.done) {
      playerRef.value.finish();
      return;
    }
    advance();
    return;
  }
  if (state.node?.type === "free" || state.node?.type === "choice") return;
  if (typing()) {
    dialogRef.value?.finish();
    return;
  }
  advance();
}

function onPick(option: StoryOption, index: number) {
  game.pick(option, index);
}

function submitCustom(text: string) {
  game.submitCustom(text);
}

/** Both panes share one suggestion request for the current node. */
function onSuggest() {
  void game.suggestActions();
}

function onSpeak() {
  if (audio.state.speaking) {
    game.stopVoice();
    return;
  }
  void game.speakCurrent(true);
}

function toggleTts() {
  game.setTts(!state.ttsOn);
  if (!state.ttsOn) game.stopVoice();
  audio.playCue("click");
}

function submitFree(text: string) {
  void game.submitFree(text);
}

function leaveFree() {
  game.leaveFree();
}

function toggleAuto() {
  autoMode.value = !autoMode.value;
  if (!autoMode.value) clearTimers();
  else if (!typing()) onTyped();
  audio.playCue("click");
}

function toggleSkip() {
  skipMode.value = !skipMode.value;
  if (!skipMode.value) clearTimers();
  else onTyped();
  audio.playCue("click");
}

function toggleMute() {
  audio.toggleMute();
  audio.playCue("click");
}

function confirmExit() {
  audio.playCue("page");
  emit("exit");
}

function replay() {
  autoMode.value = false;
  skipMode.value = false;
  panel.value = "";
  game.startNew();
}

async function onSave(slot: string) {
  const list = await game.saveSlot(slot);
  if (list) emit("save-list", list);
}

async function onDelete(slot: string) {
  const list = await game.deleteSlot(slot);
  if (list) emit("save-list", list);
}

const onKey = (event: KeyboardEvent) => {
  const target = event.target as HTMLElement | null;
  if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA")) return;

  if (event.key === "Escape") {
    panel.value = "";
    return;
  }
  if (event.key === " " || event.key === "Enter") {
    event.preventDefault();
    onStageClick();
    return;
  }
  const key = event.key.toLowerCase();
  if (key === "l") panel.value = panel.value === "log" ? "" : "log";
  if (key === "s") panel.value = panel.value === "saves" ? "" : "saves";
  if (key === "a") toggleAuto();
  if (key === "m") toggleMute();
};

watch(
  () => state.nodeId,
  () => {
    clearTimers();
    // Rain scenes get their ambient bed; every other scene keeps it silent.
    const cue = props.boot.audio.cues["rain"];
    if (!cue) return;
    if ((state.bgKey || "").includes("rain")) {
      void audio.playBed("ambient", cue.url, 0.22 * props.settings.sfx_volume);
    } else {
      audio.stopBed("ambient");
    }
  }
);

onMounted(() => window.addEventListener("keydown", onKey));
onUnmounted(() => {
  clearTimers();
  window.removeEventListener("keydown", onKey);
});

</script>

<style scoped>
.stage {
  position: fixed;
  inset: 0;
  overflow: hidden;
  background: #05080f;
  user-select: none;
  /* Shared with SpriteCard: the bust's width, and therefore how much the
     dialogue box has to move its text to the right. */
  --bust-w: min(30vh, 19vw, 260px);
}

.bg {
  position: absolute;
  inset: -2%;
  background-size: cover;
  background-position: center;
  transition: opacity 0.9s ease, transform 12s linear;
  animation: slow-zoom 26s ease-in-out infinite alternate;
}

@keyframes slow-zoom {
  from {
    transform: scale(1.02);
  }
  to {
    transform: scale(1.08);
  }
}

.bg-fade-enter-active,
.bg-fade-leave-active {
  transition: opacity 0.9s ease;
}

.bg-fade-enter-from,
.bg-fade-leave-to {
  opacity: 0;
}

.bg.fallback {
  filter: blur(1px) brightness(0.8);
}

.vignette {
  position: absolute;
  inset: 0;
  background:
    radial-gradient(ellipse at 50% 45%, transparent 42%, rgba(3, 5, 11, 0.55) 100%),
    linear-gradient(0deg, rgba(3, 5, 11, 0.9) 0%, transparent 42%);
  pointer-events: none;
}

.grain {
  position: absolute;
  inset: 0;
  opacity: 0.05;
  pointer-events: none;
  background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='120' height='120'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.9' numOctaves='2'/%3E%3C/filter%3E%3Crect width='120' height='120' filter='url(%23n)' opacity='0.6'/%3E%3C/svg%3E");
}

.hud {
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
  z-index: 15;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  padding: 16px clamp(16px, 3vw, 40px);
  background: linear-gradient(180deg, rgba(3, 5, 11, 0.72), transparent);
}

.left {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 11px;
  letter-spacing: 0.16em;
  color: rgba(247, 241, 232, 0.5);
}

.chapter {
  font-family: var(--serif);
  font-size: 13px;
  color: var(--gold);
  letter-spacing: 0.2em;
}

.sep {
  opacity: 0.3;
}

.drawing {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-left: 10px;
  padding: 3px 9px;
  border-radius: 99px;
  border: 1px solid rgba(255, 183, 209, 0.25);
  color: rgba(255, 183, 209, 0.8);
  font-size: 9.5px;
}

.drawing i {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--sakura);
  animation: blink 1.1s ease-in-out infinite;
}

@keyframes blink {
  50% {
    opacity: 0.2;
  }
}

.right {
  display: flex;
  align-items: center;
  gap: 6px;
}

.affection {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-right: 8px;
  padding: 4px 12px;
  border-radius: 99px;
  border: 1px solid rgba(255, 183, 209, 0.22);
  background: rgba(8, 12, 24, 0.5);
}

.heart {
  color: var(--sakura);
  font-size: 11px;
  text-shadow: 0 0 10px rgba(255, 183, 209, 0.7);
}

.bar {
  width: 74px;
  height: 3px;
  border-radius: 99px;
  background: rgba(247, 241, 232, 0.14);
  overflow: hidden;
}

.bar i {
  display: block;
  height: 100%;
  border-radius: 99px;
  background: linear-gradient(90deg, #ff9fc1, #ffd9e6);
  transition: width 0.6s cubic-bezier(0.2, 0.8, 0.2, 1);
}

.num {
  font-size: 10px;
  color: var(--gold);
  font-variant-numeric: tabular-nums;
}

.tool {
  padding: 6px 11px;
  border-radius: 8px;
  font-size: 10.5px;
  letter-spacing: 0.12em;
  color: rgba(247, 241, 232, 0.6);
  border: 1px solid transparent;
  transition: all 0.18s ease;
}

.tool:hover {
  color: #fff;
  background: rgba(255, 183, 209, 0.12);
  border-color: rgba(255, 183, 209, 0.25);
}

.tool.icon {
  font-size: 13px;
}

.dock {
  position: absolute;
  left: 0;
  right: 0;
  bottom: clamp(16px, 3vh, 34px);
  z-index: 20;
}

/* Leaves the bottom-left corner of the box to the bust instead of letting
   text run underneath her. */
.dock.has-bust :deep(.dialog) {
  padding-left: calc(var(--bust-w) + clamp(14px, 2vw, 30px));
}

.branching {
  position: absolute;
  left: 50%;
  top: 46%;
  z-index: 24;
  transform: translateX(-50%);
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 11px 20px;
  border-radius: 99px;
  font-family: var(--serif);
  font-size: 12.5px;
  letter-spacing: 0.2em;
  color: rgba(255, 235, 244, 0.9);
  background: rgba(10, 14, 28, 0.82);
  border: 1px solid rgba(255, 183, 209, 0.35);
  box-shadow: 0 18px 44px rgba(0, 0, 0, 0.5);
  backdrop-filter: blur(12px);
}

.dots {
  display: inline-flex;
  gap: 3px;
}

.dots i {
  width: 4px;
  height: 4px;
  border-radius: 50%;
  background: var(--sakura);
  animation: dot 1.1s ease-in-out infinite;
}

.dots i:nth-child(2) {
  animation-delay: 0.15s;
}

.dots i:nth-child(3) {
  animation-delay: 0.3s;
}

@keyframes dot {
  50% {
    opacity: 0.2;
    transform: translateY(-2px);
  }
}

.modes {
  position: absolute;
  right: clamp(16px, 3vw, 40px);
  bottom: calc(clamp(16px, 3vh, 34px) + 168px);
  z-index: 21;
  display: flex;
  gap: 6px;
}

.mode-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 11px;
  border-radius: 99px;
  border: 1px solid rgba(247, 241, 232, 0.14);
  background: rgba(8, 12, 24, 0.55);
  font-size: 10px;
  letter-spacing: 0.14em;
  color: rgba(247, 241, 232, 0.5);
  transition: all 0.2s ease;
}

.mode-btn.on {
  color: #2a1020;
  background: linear-gradient(120deg, rgba(255, 123, 168, 0.9), rgba(255, 183, 209, 0.8));
  border-color: transparent;
}

.tick {
  width: 4px;
  height: 4px;
  border-radius: 50%;
  background: #2a1020;
}

.ending {
  position: fixed;
  inset: 0;
  z-index: 55;
  display: flex;
  align-items: center;
  justify-content: center;
  background: rgba(3, 5, 11, 0.82);
  backdrop-filter: blur(8px);
}

.ending-card {
  width: min(540px, 90vw);
  padding: 40px 38px 32px;
  border-radius: 24px;
  text-align: center;
  background: linear-gradient(180deg, rgba(20, 16, 32, 0.95), rgba(8, 11, 22, 0.96));
  border: 1px solid rgba(240, 209, 154, 0.28);
  box-shadow: 0 40px 100px rgba(0, 0, 0, 0.6);
  animation: card-in 0.7s cubic-bezier(0.2, 0.8, 0.2, 1) both;
}

@keyframes card-in {
  from {
    opacity: 0;
    transform: translateY(18px) scale(0.98);
  }
}

.seal {
  width: 54px;
  height: 54px;
  margin: 0 auto 18px;
  border-radius: 50%;
  border: 1px solid rgba(255, 123, 168, 0.5);
  display: flex;
  align-items: center;
  justify-content: center;
  font-family: var(--serif);
  font-size: 22px;
  color: var(--sakura);
  box-shadow: 0 0 30px rgba(255, 123, 168, 0.25);
}

.ending-card h2 {
  margin: 0 0 16px;
  font-family: var(--serif);
  font-size: 24px;
  font-weight: 500;
  letter-spacing: 0.28em;
  color: var(--gold);
}

.ending-text {
  margin: 0 0 28px;
  font-family: var(--serif);
  font-size: 14px;
  line-height: 2;
  color: rgba(247, 241, 232, 0.72);
  white-space: pre-wrap;
}

.ending-actions {
  display: flex;
  gap: 10px;
  justify-content: center;
  flex-wrap: wrap;
}

@media (max-width: 760px) {
  .stage {
    --bust-w: min(26vh, 24vw, 160px);
  }
  .hud {
    padding: 10px 12px;
  }
  .left {
    display: none;
  }
  .right {
    margin-left: auto;
  }
  .affection {
    display: none;
  }
  .modes {
    bottom: calc(clamp(16px, 3vh, 34px) + 232px);
    right: 12px;
  }
  .tool {
    padding: 5px 7px;
  }
}
</style>
