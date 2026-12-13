<template>
  <div class="dialog" :class="{ thinking: !done, player: tone === 'player' }" @click.stop="onClick">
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

    <p class="text">
      {{ shown }}<span v-if="!done" class="caret">▍</span>
    </p>

    <div class="bottom">
      <span class="hint">{{ done ? "单击 / 空格 继续" : "单击可跳过打字" }}</span>
      <span class="next" :class="{ show: done }">▼</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, watch } from "vue";
import { audio } from "@/composables/useAudio";
import { useTypewriter } from "@/composables/useTypewriter";

const props = withDefaults(
  defineProps<{
    text: string;
    speaker?: string;
    speed?: number;
    sound?: boolean;
    voiceReady?: boolean;
    speaking?: boolean;
    ttsBusy?: boolean;
    /** ``player`` renders the line the player just said, not the heroine's. */
    tone?: "heroine" | "player";
  }>(),
  { speaker: "千雪", speed: 36, sound: true, voiceReady: false, speaking: false, ttsBusy: false, tone: "heroine" }
);

const emit = defineEmits<{ advance: []; done: []; speak: [] }>();

const { shown, done, type, finish } = useTypewriter();

function start() {
  type(
    props.text || "",
    props.speed,
    (index) => {
      if (!props.sound) return;
      if (index % 3 !== 0) return;
      audio.typeTick(1180 + Math.random() * 520, 0.012);
    },
    () => emit("done")
  );
}

watch(
  () => [props.text, props.speed],
  () => start(),
  { immediate: true }
);

function onSpeak() {
  emit("speak");
}

function onClick() {
  if (!done.value) {
    finish();
    audio.playCue("click", { volume: 0.5, maxMs: 110 });
    return;
  }
  emit("advance");
}

onMounted(() => {
  if (!props.text) start();
});

defineExpose({ finish, done, shown });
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

.text {
  margin: 0;
  min-height: 3.6em;
  font-family: var(--serif);
  font-size: clamp(15.5px, 1.45vw, 19px);
  line-height: 1.95;
  letter-spacing: 0.05em;
  color: #f4eee4;
  text-shadow: 0 1px 12px rgba(0, 0, 0, 0.5);
  white-space: pre-wrap;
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
  margin-top: 10px;
  height: 16px;
}

.hint {
  font-size: 10.5px;
  letter-spacing: 0.16em;
  color: rgba(247, 241, 232, 0.32);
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

@media (max-width: 760px) {
  .dialog {
    width: 96vw;
    padding: 18px 18px 12px;
    border-radius: 18px;
  }
  .text {
    font-size: 15px;
    line-height: 1.8;
    min-height: 4.4em;
  }
  .hint {
    font-size: 9.5px;
  }
}
</style>
