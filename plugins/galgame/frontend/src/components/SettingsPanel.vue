<template>
  <div class="overlay" @click.self="$emit('close')">
    <div class="panel settings">
      <header>
        <div>
          <h2>设置</h2>
          <p class="hint">声音、文字与绘卷</p>
        </div>
        <button class="btn ghost small" @click="$emit('close')">关闭</button>
      </header>

      <div class="body scroll">
        <section>
          <h3>声音</h3>
          <div class="row">
            <label>背景音乐</label>
            <input
              type="range"
              min="0"
              max="1"
              step="0.01"
              :value="settings.bgm_volume"
              @input="onVolume('bgm_volume', $event)"
            />
            <span class="val">{{ Math.round(settings.bgm_volume * 100) }}%</span>
          </div>
          <div class="row">
            <label>音效</label>
            <input
              type="range"
              min="0"
              max="1"
              step="0.01"
              :value="settings.sfx_volume"
              @input="onVolume('sfx_volume', $event)"
            />
            <span class="val">{{ Math.round(settings.sfx_volume * 100) }}%</span>
          </div>
          <div class="row">
            <label>静音</label>
            <button class="btn ghost small" @click="toggleMute">
              {{ muted ? "已静音 · 点击恢复" : "未静音 · 点击静音" }}
            </button>
          </div>
          <p class="note">
            音效来源：{{ audioMode }}<template v-if="packNote"> · {{ packNote }}</template>
          </p>
        </section>

        <VoicePanel
          :status="tts"
          :voice="settings.tts_voice"
          :auto="settings.tts_auto"
          :volume="settings.tts_volume"
          :character-voice="characterVoice"
          :clone-model="tts.clone_model"
          :ui-language="settings.ui_language"
          :tts-language="settings.tts_language"
          @change="$emit('change', $event)"
        />

        <section>
          <h3>文字</h3>
          <div class="row">
            <label>打字速度</label>
            <input
              type="range"
              min="0"
              max="90"
              step="2"
              :value="settings.text_speed"
              @input="onNumber('text_speed', $event)"
            />
            <span class="val">{{ settings.text_speed === 0 ? "瞬间" : settings.text_speed }}</span>
          </div>
          <div class="row">
            <label>每页行数</label>
            <input
              type="range"
              min="1"
              max="4"
              step="1"
              :value="settings.text_page_lines"
              @input="onNumber('text_page_lines', $event)"
            />
            <span class="val">{{ settings.text_page_lines }} 行</span>
          </div>
          <div class="row">
            <label>自动播放间隔</label>
            <input
              type="range"
              min="0.4"
              max="4"
              step="0.1"
              :value="settings.auto_delay"
              @input="onNumber('auto_delay', $event)"
            />
            <span class="val">{{ settings.auto_delay.toFixed(1) }}s</span>
          </div>
          <div class="row">
            <label>显示好感度</label>
            <button class="btn ghost small" @click="toggle('show_affection')">
              {{ settings.show_affection ? "显示" : "隐藏" }}
            </button>
          </div>
        </section>

        <section>
          <h3>绘卷</h3>
          <div class="row">
            <label>自动绘图</label>
            <button class="btn ghost small" :disabled="!drawAvailable" @click="toggle('autodraw')">
              {{ !drawAvailable ? "不可用" : settings.autodraw ? "开启" : "关闭" }}
            </button>
          </div>
          <p class="note">
            {{ drawAvailable ? `image_gen 模型：${drawModel || "跟随配置"}` : drawError || "未配置图片接口" }}
          </p>
          <p class="note">
            首次进入某个场景或表情时会现场生成并永久缓存；关闭后只显示渐变占位。
          </p>
        </section>

        <section>
          <h3>画面</h3>
          <div class="row">
            <label>全屏</label>
            <button class="btn ghost small" @click="fullscreen">进入全屏</button>
          </div>
        </section>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from "vue";
import VoicePanel from "./VoicePanel.vue";
import { audio } from "@/composables/useAudio";
import type { BootSettings, TTSStatus } from "@/types";

const props = defineProps<{
  settings: BootSettings;
  audioMode: string;
  packNote?: string;
  drawAvailable: boolean;
  drawModel?: string;
  drawError?: string;
  tts: TTSStatus;
  characterVoice?: string;
}>();

const emit = defineEmits<{
  close: [];
  change: [patch: Record<string, unknown>];
}>();

const muted = computed(() => audio.state.muted);

function onVolume(key: "bgm_volume" | "sfx_volume", event: Event) {
  const value = Number((event.target as HTMLInputElement).value);
  const next = {
    bgm_volume: key === "bgm_volume" ? value : props.settings.bgm_volume,
    sfx_volume: key === "sfx_volume" ? value : props.settings.sfx_volume,
  };
  audio.setVolumes(next.bgm_volume, next.sfx_volume);
  emit("change", { [key]: value });
  audio.playCue("hover", { volume: 0.8 });
}

function onNumber(key: "text_speed" | "auto_delay" | "text_page_lines", event: Event) {
  const value = Number((event.target as HTMLInputElement).value);
  emit("change", { [key]: value });
}

function toggle(key: "show_affection" | "autodraw") {
  emit("change", { [key]: !props.settings[key] });
  audio.playCue("click");
}

function toggleMute() {
  audio.toggleMute();
  audio.playCue("click");
}

function fullscreen() {
  if (!document.fullscreenElement) {
    void document.documentElement.requestFullscreen?.();
  } else {
    void document.exitFullscreen?.();
  }
}
</script>

<style scoped>
.settings {
  width: min(640px, 94vw);
  max-height: 84vh;
  display: flex;
  flex-direction: column;
  padding: 22px 24px 18px;
}

header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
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

.body {
  margin-top: 6px;
  padding-right: 8px;
}

section {
  padding: 16px 0;
  border-bottom: 1px solid rgba(255, 255, 255, 0.06);
}

section:last-child {
  border-bottom: none;
}

h3 {
  margin: 0 0 12px;
  font-size: 10.5px;
  letter-spacing: 0.26em;
  color: rgba(255, 183, 209, 0.8);
  font-weight: 500;
}

.row {
  display: grid;
  grid-template-columns: 120px 1fr auto;
  align-items: center;
  gap: 14px;
  min-height: 38px;
  font-size: 12.5px;
  color: rgba(247, 241, 232, 0.82);
}

.row label {
  color: rgba(247, 241, 232, 0.6);
  letter-spacing: 0.08em;
}

.row .btn {
  justify-self: start;
}

.val {
  font-size: 11px;
  color: var(--gold);
  font-variant-numeric: tabular-nums;
  min-width: 44px;
  text-align: right;
}

input[type="range"] {
  appearance: none;
  -webkit-appearance: none;
  height: 3px;
  border-radius: 99px;
  background: rgba(247, 241, 232, 0.16);
  outline: none;
}

input[type="range"]::-webkit-slider-thumb {
  appearance: none;
  -webkit-appearance: none;
  width: 13px;
  height: 13px;
  border-radius: 50%;
  background: var(--sakura);
  box-shadow: 0 0 12px rgba(255, 183, 209, 0.6);
  cursor: pointer;
}

.note {
  margin: 10px 0 0;
  font-size: 10.5px;
  line-height: 1.7;
  color: rgba(247, 241, 232, 0.38);
}

@media (max-width: 600px) {
  .row {
    grid-template-columns: 92px 1fr auto;
    gap: 8px;
  }
}
</style>
