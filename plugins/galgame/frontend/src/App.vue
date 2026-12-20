<template>
  <LoadingScreen
    v-if="phase === 'loading'"
    :progress="progress"
    :ready="ready"
    :status="statusText"
    :audio-mode="audioMode"
    @complete="onLoaded"
  />

  <TitleScreen
    v-else-if="phase === 'title' && boot"
    :title="boot.story.title"
    :subtitle="boot.story.subtitle"
    :character="boot.character.name"
    :bg-url="game?.state.titleBg || ''"
    :audio-mode="audioMode"
    :draw-ready="boot.autodraw.available"
    :draw-model="boot.autodraw.model"
    :save-count="saves.length"
    :last-save="lastSave"
    :stories="boot.stories"
    :voice-mode="voiceMode"
    @start="startGame"
    @continue="continueGame"
    @load="panel = 'saves'"
    @settings="panel = 'settings'"
    @about="panel = 'about'"
    @gallery="panel = 'gallery'"
    @stories="panel = 'stories'"
  />

  <GameStage
    v-else-if="phase === 'game' && boot && game"
    :game="game"
    :boot="boot"
    :settings="settings"
    :saves="saves"
    @exit="backToTitle"
    @settings="panel = 'settings'"
    @save-list="onSaveList"
  />

  <SavePanel
    v-if="panel === 'saves'"
    mode="load"
    :saves="saves"
    @close="panel = ''"
    @load="loadSlot"
    @delete="deleteSlot"
  />

  <SettingsPanel
    v-if="panel === 'settings' && boot"
    :settings="settings"
    :audio-mode="audioMode"
    :pack-note="packNote"
    :draw-available="boot.autodraw.available"
    :draw-model="boot.autodraw.model"
    :draw-error="boot.autodraw.error"
    :tts="boot.tts"
    :character-voice="boot.character.voice"
    @close="panel = ''"
    @change="onSettingsChange"
  />

  <StorySelectPanel
    v-if="panel === 'stories' && boot"
    :stories="boot.stories"
    :current="boot.story.id"
    @close="panel = ''"
    @select="switchStory"
  />

  <AboutPanel v-if="panel === 'about'" @close="panel = ''" />

  <GalleryPanel
    v-if="panel === 'gallery' && boot"
    :story-id="boot.story.id"
    :initial="boot.gallery"
    @close="panel = ''"
  />

  <div class="toasts" aria-live="polite">
    <transition-group name="toast">
      <div
        v-for="toast in toasts"
        :key="toast.id"
        class="toast"
        :class="toast.tone"
      >
        {{ toast.text }}
      </div>
    </transition-group>
  </div>

  <div v-if="loadError" class="error-overlay">
    <div class="panel error-card">
      <h2>后端没有回应喵…</h2>
      <p>{{ loadError }}</p>
      <p class="hint">
        请确认 Agent 正在运行，并且 <code>plugins/config/galgame/config.yaml</code>
        里 <code>enabled: true</code>。
      </p>
      <button class="btn primary" @click="reload">重试</button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from "vue";
import LoadingScreen from "@/components/LoadingScreen.vue";
import TitleScreen from "@/components/TitleScreen.vue";
import GameStage from "@/components/GameStage.vue";
import SavePanel from "@/components/SavePanel.vue";
import SettingsPanel from "@/components/SettingsPanel.vue";
import AboutPanel from "@/components/AboutPanel.vue";
import GalleryPanel from "@/components/GalleryPanel.vue";
import StorySelectPanel from "@/components/StorySelectPanel.vue";
import { api } from "@/api";
import { audio } from "@/composables/useAudio";
import { createGame, type Game } from "@/composables/useGame";
import type { Bootstrap, BootSettings, SaveSummary } from "@/types";

const phase = ref<"loading" | "title" | "game">("loading");
const boot = ref<Bootstrap | null>(null);
const game = ref<Game | null>(null);
const saves = ref<SaveSummary[]>([]);
const panel = ref("");
const progress = ref(0);
const ready = ref(false);
const loadError = ref("");
const statusText = ref("点亮廊下的灯笼");
const toasts = ref<{ id: number; text: string; tone: string }[]>([]);

const STATUS_LINES = [
  "点亮廊下的灯笼",
  "铺开缘结绘卷",
  "温一壶热茶",
  "整理千雪的衣角",
  "把晚风折进纸门",
];

const settings = reactive<BootSettings>({
  bgm_volume: 0.35,
  sfx_volume: 0.6,
  text_speed: 36,
  text_page_lines: 2,
  auto_play: false,
  auto_delay: 1.6,
  autodraw: true,
  show_affection: true,
  fullscreen_hint: true,
  tts_auto: true,
  tts_volume: 0.9,
  tts_voice: "",
  ui_language: "zh",
  tts_language: "ja",
});

const audioMode = computed(() => {
  if (!boot.value) return "载入音效";
  return boot.value.audio.mode === "blue_archive" ? "音效 · 蔚蓝档案" : "音效 · 合成兜底";
});

const voiceMode = computed(() => {
  const tts = boot.value?.tts;
  if (!tts?.available) return "";
  return tts.provider === "stepfun" ? `语音 · ${tts.model}` : "语音 · tts 插件";
});

const packNote = computed(() => {
  const note = boot.value?.audio.pack?.note;
  if (!note) return "";
  return note.replace(/^《蔚蓝档案》\(Blue Archive\) /, "").slice(0, 42);
});

const lastSave = computed(
  () => saves.value.find((item) => item.slot === "auto") || null
);

let progressTimer = 0;
let statusTimer = 0;
let toastId = 0;

function pushToast(text: string, tone = "info") {
  const id = (toastId += 1);
  toasts.value.push({ id, text, tone });
  window.setTimeout(() => {
    toasts.value = toasts.value.filter((item) => item.id !== id);
  }, 4200);
}

function startFakeProgress() {
  const t0 = performance.now();
  const tick = () => {
    if (ready.value) return;
    const elapsed = (performance.now() - t0) / 1000;
    const target = Math.min(92, Math.pow(elapsed / 3.4, 0.72) * 92);
    progress.value = Math.max(progress.value, target);
    progressTimer = requestAnimationFrame(tick);
  };
  progressTimer = requestAnimationFrame(tick);

  let index = 0;
  statusTimer = window.setInterval(() => {
    index = (index + 1) % STATUS_LINES.length;
    statusText.value = STATUS_LINES[index];
  }, 1400);
}

async function bootstrap() {
  try {
    const data = await api.bootstrap();
    boot.value = data;
    Object.assign(settings, data.settings || {});
    saves.value = data.saves || [];
    audio.configure(data.audio, {
      bgm: settings.bgm_volume,
      sfx: settings.sfx_volume,
    });
    audio.setVoiceVolume(settings.tts_volume);
    game.value = createGame(data);
    const g = game.value!;
    const unsub = setInterval(() => {
      while (g.state.toasts.length) {
        const toast = g.state.toasts.shift();
        if (toast) pushToast(toast.text, toast.tone);
      }
    }, 120);
    window.setTimeout(() => clearInterval(unsub), 1000 * 60 * 60 * 6);
    void g.init();
    progress.value = 100;
    ready.value = true;
    statusText.value = "准备就绪";
    window.clearInterval(statusTimer);
  } catch (err) {
    loadError.value = (err as Error).message || String(err);
    statusText.value = "无法连接后端";
    ready.value = false;
    if (progressTimer) cancelAnimationFrame(progressTimer);
  }
}

function onLoaded() {
  phase.value = "title";
  audio.playCue("chime");
}

function startGame() {
  if (!game.value) return;
  panel.value = "";
  phase.value = "game";
  game.value.startNew();
  startBgm();
}

async function continueGame() {
  if (!game.value) return;
  const ok = await game.value.loadSlot("auto");
  if (!ok) return;
  panel.value = "";
  phase.value = "game";
  startBgm();
}

async function loadSlot(slot: string) {
  if (!game.value) return;
  const ok = await game.value.loadSlot(slot);
  if (!ok) return;
  panel.value = "";
  phase.value = "game";
  startBgm();
}

async function switchStory(id: string) {
  if (!game.value || !boot.value) return;
  panel.value = "";
  const ok = await game.value.switchStory(id);
  if (!ok) {
    panel.value = "stories";
    return;
  }
  pushToast(`已切换到「${boot.value.story.title}」`, "good");
  void refreshSaves();
}

async function deleteSlot(slot: string) {
  if (!game.value) return;
  const list = await game.value.deleteSlot(slot);
  if (list) saves.value = list;
}

function onSaveList(list: SaveSummary[]) {
  saves.value = list;
}

function backToTitle() {
  panel.value = "";
  phase.value = "title";
  void refreshSaves();
}

async function refreshSaves() {
  try {
    const res = await api.saves(boot.value?.story.id || "");
    saves.value = res.saves;
  } catch {
    /* keep current list */
  }
}

// Saves are per story: switching heroine must swap the slot list too.
watch(() => boot.value?.story.id, () => void refreshSaves());

function startBgm() {
  // The AI can move the soundtrack per beat; ``state.music`` remembers the
  // current mood (and is saved with the slot), so resume it rather than
  // always snapping back to the main theme.
  if (game.value) {
    game.value.applyMusic(game.value.state.music || "theme");
    return;
  }
  const cue = boot.value?.audio?.cues?.bgm;
  if (!cue) return;
  void audio.playBed("bgm", cue.url, Math.max(0.08, settings.bgm_volume * 0.9));
}

function onSettingsChange(patch: Record<string, unknown>) {
  Object.assign(settings, patch);
  if ("bgm_volume" in patch || "sfx_volume" in patch) {
    audio.setVolumes(settings.bgm_volume, settings.sfx_volume);
  }
  if ("autodraw" in patch && game.value && boot.value) {
    game.value.state.drawAvailable = Boolean(patch.autodraw) && boot.value.autodraw.available;
    pushToast(patch.autodraw ? "自动绘图已开启" : "自动绘图已关闭，只显示渐变占位", "info");
  }
  if ("tts_auto" in patch && game.value) game.value.setTts(Boolean(patch.tts_auto));
  if (("ui_language" in patch || "tts_language" in patch) && game.value && boot.value) {
    const key = "ui_language" in patch ? "ui_language" : "tts_language";
    void game.value.setLanguage(key, patch[key] as "zh" | "ja");
  }
  if ("tts_volume" in patch && game.value) game.value.setVolume(Number(patch.tts_volume));
  if ("tts_voice" in patch && game.value) game.value.setVoice(String(patch.tts_voice));
  void game.value?.saveSettings(patch);
}

function reload() {
  window.location.reload();
}

onMounted(() => {
  startFakeProgress();
  void bootstrap();
});

window.addEventListener("beforeunload", () => {
  if (progressTimer) cancelAnimationFrame(progressTimer);
  if (statusTimer) window.clearInterval(statusTimer);
});
</script>

<style scoped>
.toasts {
  position: fixed;
  right: 20px;
  bottom: 22px;
  z-index: 90;
  display: flex;
  flex-direction: column;
  gap: 8px;
  pointer-events: none;
}

.toast {
  padding: 10px 16px;
  border-radius: 12px;
  font-size: 12px;
  letter-spacing: 0.06em;
  color: rgba(247, 241, 232, 0.9);
  background: rgba(10, 14, 26, 0.92);
  border: 1px solid rgba(240, 209, 154, 0.24);
  box-shadow: 0 14px 34px rgba(0, 0, 0, 0.45);
  animation: toast-in 0.3s ease both;
}

.toast.good {
  border-color: rgba(255, 183, 209, 0.4);
}

.toast.warn {
  border-color: rgba(255, 160, 120, 0.45);
}

@keyframes toast-in {
  from {
    opacity: 0;
    transform: translateY(8px);
  }
}

.toast-enter-active,
.toast-leave-active {
  transition: opacity 0.3s ease, transform 0.3s ease;
}

.toast-enter-from,
.toast-leave-to {
  opacity: 0;
  transform: translateY(8px);
}

.error-overlay {
  position: fixed;
  inset: 0;
  z-index: 500;
  display: flex;
  align-items: center;
  justify-content: center;
  background: rgba(4, 6, 12, 0.82);
}

.error-card {
  width: min(460px, 90vw);
  padding: 30px 28px;
  text-align: center;
}

.error-card h2 {
  margin: 0 0 12px;
  font-family: var(--serif);
  font-size: 20px;
  letter-spacing: 0.16em;
  color: var(--gold);
}

.error-card p {
  margin: 0 0 14px;
  font-size: 13px;
  line-height: 1.8;
  color: rgba(247, 241, 232, 0.7);
}

.error-card code {
  padding: 1px 5px;
  border-radius: 5px;
  background: rgba(255, 255, 255, 0.08);
  font-size: 11px;
}
</style>
