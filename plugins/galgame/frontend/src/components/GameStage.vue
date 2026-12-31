<template>
  <div class="stage" @click.self="onStageClick" @contextmenu.prevent="onContextMenu">
    <!-- 背景 → CG（CG 有自己的图，盖在背景上；退场时背景还在） -->
    <transition name="bg-fade">
      <div
        v-if="stageImage"
        :key="stageImage"
        class="bg"
        :class="{ cg: Boolean(state.cgUrl) }"
        :style="{ backgroundImage: `url('${stageImage}')` }"
      ></div>
    </transition>
    <div v-if="!stageImage" class="bg fallback" :style="{ backgroundImage: gradient(state.bgKey || 'scene') }"></div>
    <div class="vignette"></div>
    <div class="grain"></div>

    <!-- HUD -->
    <header v-if="!hidden" class="hud">
      <div class="left">
        <span class="chapter">{{ boot.story.title }}</span>
        <span class="sep">/</span>
        <span class="line">第 {{ state.line }} 幕</span>
        <span v-if="castNames" class="cast" :title="`在场角色：${castNames}`">登场 · {{ castNames }}</span>
        <span v-if="state.cgLoading" class="drawing"><i></i>CG 绘制中</span>
        <span v-else-if="state.bgLoading" class="drawing"><i></i>背景绘制中</span>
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
        <button
          v-if="state.endingEnabled && state.branchEnabled && state.node && !state.ending && !state.branching"
          class="tool ending-tool"
          :class="{ armed: endingAsk }"
          :title="endingAsk ? '再点一次，让 AI 为这段故事写下结局' : '生成结局：让 AI 顺着此刻的对话收束这段故事'"
          @click.stop="askEnding"
        >
          {{ endingAsk ? "确定收束？" : "结局" }}
        </button>
        <button class="tool icon" :title="audio.state.muted ? '取消静音 (M)' : '静音 (M)'" @click.stop="toggleMute">
          {{ audio.state.muted ? "🔇" : "🔊" }}
        </button>
        <button class="tool" title="隐藏对话框与立绘，只看背景（右键 / H）" @click.stop="toggleHidden">隐藏</button>
        <button class="tool" title="回到标题" @click.stop="confirmExit">标题</button>
      </div>
    </header>

    <!-- 立绘：柚子社式舞台立绘——旁白与 CG 时退场，说话的人亮着 -->
    <transition name="sprite-stage">
      <SpriteCard
        v-if="spriteVisible"
        :url="spriteUrl"
        :emotion="state.spriteEmotion"
        :loading="state.spriteLoading"
        :name="boot.character.name"
        :speaking="spriteSpeaking"
        :position="spritePosition"
      />
    </transition>

    <!-- 底部 -->
    <footer v-if="!state.ending && !hidden" class="dock" @click.stop>
      <!-- 玩家自己刚说出的话：先看她/他，再让对方回应 -->
      <DialogBox
        v-if="state.playerLine"
        ref="playerRef"
        class="player-beat"
        :text="state.playerLine.text"
        :speaker="state.playerLine.speaker"
        :speed="Math.max(28, settings.text_speed)"
        :page-lines="settings.text_page_lines || 2"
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
        :action="state.node.action || ''"
        :speaker="state.node.speaker || boot.character.display_name"
        :tone="state.node.narration ? 'narration' : 'heroine'"
        :speed="settings.text_speed"
        :page-lines="settings.text_page_lines || 2"
        :voice-ready="state.ttsAvailable && canSpeak"
        :speaking="audio.state.speaking"
        :tts-busy="state.ttsBusy"
        @advance="advance"
        @done="onTyped"
        @speak="onSpeak"
      />
    </footer>

    <!-- 隐藏界面时留一个安静的小入口 -->
    <transition name="fade">
      <button v-if="hidden" class="unhide" title="显示界面（右键 / H）" @click.stop="toggleHidden">
        👁 显示界面
      </button>
    </transition>

    <!-- 自动/快进 -->
    <div v-if="!hidden" class="modes" @click.stop>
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
        {{ state.refining ? "正在把你选的举动写得更像样…" : "剧情正在展开…" }}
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
          <div v-if="state.node?.ending_title" class="ending-branch">
            {{ state.node.ending_title }}
          </div>
          <p class="ending-text">{{ state.node?.text }}</p>
          <p class="ending-note">
            {{ state.archived ? "这段故事已收进「场景回顾」，随时可以回来重读" : "这段故事可以在「场景回顾」里重读" }}
          </p>
          <div class="ending-actions">
            <button class="btn primary" @click="emit('exit')">回到标题</button>
            <button class="btn ghost" @click="replay">再读一遍</button>
            <button class="btn ghost" @click="panel = 'gallery'">场景回顾</button>
          </div>
        </div>
      </div>
    </transition>

    <GalleryPanel
      v-if="panel === 'gallery'"
      :story-id="boot.story.id"
      :initial="boot.gallery"
      initial-tab="replays"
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
import { diffOf } from "@/emotion";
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
/** Right-click (or the 隐藏 button) strips the UI down to the background. */
const hidden = ref(false);
/** Two-step "生成结局": first click arms, second click commits. */
const endingAsk = ref(false);
let endingTimer: number | null = null;

const maxAffection = computed(() => props.boot.story.affection_max || 20);
const affectionPct = computed(() =>
  Math.max(0, Math.min(100, (state.affection / maxAffection.value) * 100))
);

const spriteUrl = computed(() => {
  const diff = diffOf(state.spriteEmotion || "normal");
  return state.sprites[diff] || state.spriteUrl || "";
});

/** The sprite is on stage whenever a scene line is up (not CG, not ending). */
const spriteVisible = computed(() => {
  if (!state.node || state.node.type === "end") return false;
  if (state.stageCg || hidden.value) return false;
  // Third-person narration clears the stage, exactly like the reference
  // game: sprites leave, the box says its line, the next speaker re-enters.
  return !state.node.narration;
});

/** Speaking characters are lit; listeners (and the heroine during the
 * player's line) stand dimmed on their slot. */
const spriteSpeaking = computed(() => {
  const node = state.node;
  if (!node || state.playerLine) return false;
  if (node.narration) return false;
  const speaker = String(node.speaker || "").trim();
  if (!speaker) return true;
  return [props.boot.character.display_name, props.boot.character.name]
    .filter(Boolean)
    .includes(speaker);
});

/** Stage slot: left / center / right, whatever the last positioned line set. */
const spritePosition = computed(() => {
  const slot = String(state.spritePosition || "center");
  return ["left", "center", "right"].includes(slot) ? slot : "center";
});

/** What fills the stage: the CG when one is up, otherwise the background. */
const stageImage = computed(() => state.cgUrl || state.bgUrl);

/** Multi-character beats list everyone on stage (the heroine alone stays quiet). */
const castNames = computed(() => {
  const names = (state.node?.cast || [])
    .map((item) => String(item.name || "").trim())
    .filter(Boolean);
  const unique = names.filter((name, index) => names.indexOf(name) === index);
  return unique.length > 1 ? unique.join("・") : "";
});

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

/** Right-click anywhere on the stage toggles the "background only" view. */
function onContextMenu() {
  if (state.ending) return;
  toggleHidden();
}

function toggleHidden() {
  if (panel.value) return;
  hidden.value = !hidden.value;
  audio.playCue(hidden.value ? "page" : "click");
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

/**
 * Auto / skip schedule the *next page* first: a long line is read page by
 * page, and only the last page advances the scene.
 */
function onTyped(last = true) {
  const node = state.node;
  if (!node || node.type === "choice" || node.type === "free") return;
  if (!last) {
    if (skipMode.value) {
      skipTimer = window.setTimeout(() => dialogRef.value?.step(), 60);
    } else if (autoMode.value) {
      autoTimer = window.setTimeout(
        () => dialogRef.value?.step(),
        Math.max(420, props.settings.auto_delay * 420)
      );
    }
    return;
  }
  if (skipMode.value) {
    skipTimer = window.setTimeout(advance, 90);
    return;
  }
  if (autoMode.value) {
    autoTimer = window.setTimeout(advance, Math.max(300, props.settings.auto_delay * 1000));
  }
}

/** Skip/auto also carry the player's own line forward, page by page. */
function onPlayerTyped(last = true) {
  if (!last) {
    if (skipMode.value) skipTimer = window.setTimeout(() => playerRef.value?.step(), 60);
    else if (autoMode.value) {
      autoTimer = window.setTimeout(
        () => playerRef.value?.step(),
        Math.max(420, props.settings.auto_delay * 420)
      );
    }
    return;
  }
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
  if (hidden.value) {
    // Hidden view: a click brings the box back instead of silently skipping
    // a page the player could not see.
    toggleHidden();
    return;
  }
  if (state.playerLine) {
    if (playerRef.value) playerRef.value.step();
    else advance();
    return;
  }
  if (state.node?.type === "free" || state.node?.type === "choice") return;
  if (dialogRef.value) dialogRef.value.step();
  else advance();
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
  else if (typing()) dialogRef.value?.finish();
  else onTyped(dialogRef.value ? !dialogRef.value.more : true);
  audio.playCue("click");
}

function toggleSkip() {
  skipMode.value = !skipMode.value;
  if (!skipMode.value) clearTimers();
  else if (typing()) dialogRef.value?.finish();
  else onTyped(dialogRef.value ? !dialogRef.value.more : true);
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

function askEnding() {
  if (state.ending || state.branching) return;
  audio.playCue("click");
  if (endingAsk.value) {
    endingAsk.value = false;
    if (endingTimer) window.clearTimeout(endingTimer);
    endingTimer = null;
    void game.generateEnding();
    return;
  }
  endingAsk.value = true;
  if (endingTimer) window.clearTimeout(endingTimer);
  endingTimer = window.setTimeout(() => {
    endingAsk.value = false;
    endingTimer = null;
  }, 4200);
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
    if (hidden.value) hidden.value = false;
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
  if (key === "h") toggleHidden();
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
  if (endingTimer) window.clearTimeout(endingTimer);
  endingTimer = null;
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
  /* Shared with SpriteCard: how tall a standing sprite is, and therefore how
     far up from the bottom edge she reaches. The dialog box simply overlays
     her lower body, Yuzu-style. */
  --sprite-h: min(64vh, 52vw);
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

/* A CG is a finished illustration: keep it sharp, no slow drift. */
.bg.cg {
  animation: none;
  transform: none;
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

.cast {
  margin-left: 4px;
  padding: 3px 9px;
  border-radius: 99px;
  border: 1px solid rgba(240, 209, 154, 0.22);
  color: rgba(240, 209, 154, 0.68);
  font-size: 9.5px;
  letter-spacing: 0.08em;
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

/* “生成结局”: armed state waits for a second click. */
.tool.ending-tool {
  color: rgba(255, 214, 156, 0.78);
}

.tool.ending-tool.armed {
  color: #1a1020;
  background: linear-gradient(120deg, #ffd39b, #ffb7d1);
  border-color: rgba(255, 214, 156, 0.6);
  animation: ending-pulse 1.1s ease-in-out infinite;
}

@keyframes ending-pulse {
  0%, 100% { box-shadow: 0 0 0 0 rgba(255, 183, 209, 0.35); }
  50% { box-shadow: 0 0 0 5px rgba(255, 183, 209, 0); }
}

.dock {
  position: absolute;
  left: 0;
  right: 0;
  bottom: clamp(16px, 3vh, 34px);
  z-index: 20;
}

/* Sprite leaving the stage (narration / CG): a quiet fade, no pop. */
.sprite-stage-leave-active {
  transition: opacity 0.5s ease;
}
.sprite-stage-leave-to {
  opacity: 0;
}
.sprite-stage-enter-active {
  transition: opacity 0.3s ease;
}
.sprite-stage-enter-from {
  opacity: 0;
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

/* Background-only view: the way back in, quiet enough not to spoil the shot. */
.unhide {
  position: absolute;
  right: clamp(16px, 3vw, 40px);
  bottom: clamp(16px, 3vh, 34px);
  z-index: 30;
  padding: 8px 16px;
  border-radius: 99px;
  font-size: 11px;
  letter-spacing: 0.14em;
  color: rgba(247, 241, 232, 0.6);
  background: rgba(8, 12, 24, 0.45);
  border: 1px solid rgba(247, 241, 232, 0.14);
  backdrop-filter: blur(10px);
  opacity: 0.5;
  transition: opacity 0.2s ease, color 0.2s ease, border-color 0.2s ease;
}

.unhide:hover {
  opacity: 1;
  color: #fff;
  border-color: rgba(255, 183, 209, 0.4);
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

.ending-branch {
  display: inline-block;
  margin: 0 0 16px;
  padding: 4px 14px;
  border-radius: 999px;
  border: 1px solid rgba(255, 183, 209, 0.4);
  background: rgba(255, 123, 168, 0.12);
  color: var(--sakura);
  font-family: var(--serif);
  font-size: 12px;
  letter-spacing: 0.14em;
}

.ending-text {
  margin: 0 0 28px;
  font-family: var(--serif);
  font-size: 14px;
  line-height: 2;
  color: rgba(247, 241, 232, 0.72);
  white-space: pre-wrap;
}

.ending-note {
  margin: -14px 0 22px;
  font-size: 11px;
  letter-spacing: 0.12em;
  color: rgba(240, 209, 154, 0.6);
}

.ending-actions {
  display: flex;
  gap: 10px;
  justify-content: center;
  flex-wrap: wrap;
}

@media (max-width: 760px) {
  .stage {
    --sprite-h: min(54vh, 74vw);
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
