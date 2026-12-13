<template>
  <div class="choice-wrap">
    <div class="prompt">
      <span class="glyph">✦</span>
      <span>{{ prompt }}</span>
    </div>
    <div class="options">
      <button
        v-for="(option, index) in options"
        :key="option.text + index"
        class="option"
        :style="{ animationDelay: index * 70 + 'ms' }"
        @mouseenter="onHover"
        @click="pick(option, index)"
      >
        <span class="index">{{ String(index + 1).padStart(2, "0") }}</span>
        <span class="text">{{ option.text }}</span>
        <span class="aff" :class="{ minus: option.affection < 0 }">
          {{ option.affection > 0 ? "+" + option.affection : option.affection || "" }}
        </span>
        <span class="arrow">›</span>
      </button>
    </div>

    <div v-if="allowCustom" class="custom">
      <div class="custom-head">
        <span class="spark">✎</span>
        <span>{{ hint || "也可以自己写一个举动，剧情会顺着你的选择继续。" }}</span>
      </div>
      <div v-if="canSuggest" class="idea">
        <button
          class="idea-btn"
          :disabled="busy || suggestBusy"
          :title="suggestions.length ? '换一批新的主意' : '让模型帮你想几个可以做的事'"
          @click="requestSuggest"
        >
          <span class="spark">✦</span>
          {{ suggestBusy ? "正在想…" : suggestions.length ? "换几个" : "让 AI 想几个" }}
        </button>
        <div v-if="suggestions.length" class="chips">
          <button
            v-for="(item, index) in suggestions"
            :key="item.text + index"
            class="chip"
            :disabled="busy"
            :title="item.tone ? `风格：${item.tone}` : '点一下就直接说出口'"
            @click="useSuggestion(item)"
          >
            <span v-if="item.tone" class="tone">{{ item.tone }}</span>
            <span class="chip-text">{{ item.text }}</span>
          </button>
        </div>
      </div>
      <div class="custom-row">
        <textarea
          v-model="draft"
          class="custom-input"
          rows="2"
          :placeholder="placeholder || '写下你想做的事或想说的话……'"
          :disabled="busy"
          @keydown.enter.exact.prevent="submit"
        ></textarea>
        <button class="send" :disabled="busy || !draft.trim()" @click="submit">
          {{ busy ? "剧情展开中…" : "就这样做" }}
        </button>
      </div>
    </div>

    <div class="hint">按 1 ~ 9 也可以选择</div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, ref } from "vue";
import { audio } from "@/composables/useAudio";
import type { StoryOption, SuggestedAction } from "@/types";

const props = withDefaults(
  defineProps<{
    prompt: string;
    options: StoryOption[];
    allowCustom?: boolean;
    hint?: string;
    placeholder?: string;
    busy?: boolean;
    canSuggest?: boolean;
    suggestions?: SuggestedAction[];
    suggestBusy?: boolean;
  }>(),
  {
    allowCustom: false,
    hint: "",
    placeholder: "",
    busy: false,
    canSuggest: false,
    suggestions: () => [],
    suggestBusy: false,
  }
);

const emit = defineEmits<{
  pick: [option: StoryOption, index: number];
  custom: [text: string];
  suggest: [];
}>();

const draft = ref("");

function requestSuggest() {
  if (props.busy || props.suggestBusy) return;
  emit("suggest");
}

function useSuggestion(item: SuggestedAction) {
  const text = String(item.text || "").trim();
  if (!text || props.busy) return;
  audio.playCue("confirm", { volume: 0.8 });
  emit("custom", text);
}

function onHover() {
  audio.playCue("hover");
}

function pick(option: StoryOption, index: number) {
  audio.playCue("confirm", { volume: 0.8 });
  emit("pick", option, index);
}

function submit() {
  const text = draft.value.trim();
  if (!text || props.busy) return;
  audio.playCue("confirm", { volume: 0.8 });
  emit("custom", text);
  draft.value = "";
}

const onKey = (event: KeyboardEvent) => {
  const target = event.target as HTMLElement | null;
  if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA")) return;
  const n = Number(event.key);
  if (!Number.isInteger(n) || n < 1 || n > props.options.length) return;
  const option = props.options[n - 1];
  if (option) pick(option, n - 1);
};

onMounted(() => window.addEventListener("keydown", onKey));
onUnmounted(() => window.removeEventListener("keydown", onKey));
</script>

<style scoped>
.choice-wrap {
  position: absolute;
  left: 50%;
  bottom: 100%;
  transform: translateX(-50%);
  margin-bottom: 18px;
  width: min(720px, 92vw);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  z-index: 12;
}

.prompt {
  display: inline-flex;
  align-items: center;
  gap: 9px;
  padding: 7px 18px;
  border-radius: 99px;
  font-family: var(--serif);
  font-size: 12.5px;
  letter-spacing: 0.18em;
  color: rgba(247, 241, 232, 0.78);
  background: rgba(8, 12, 24, 0.7);
  border: 1px solid rgba(240, 209, 154, 0.24);
  backdrop-filter: blur(10px);
}

.glyph {
  color: var(--sakura);
  font-size: 10px;
}

.options {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 9px;
}

.option {
  display: grid;
  grid-template-columns: 34px 1fr auto 18px;
  align-items: center;
  gap: 12px;
  padding: 14px 18px;
  border-radius: 14px;
  text-align: left;
  background: linear-gradient(100deg, rgba(20, 26, 46, 0.92), rgba(12, 16, 30, 0.92));
  border: 1px solid rgba(240, 209, 154, 0.16);
  box-shadow: 0 14px 34px rgba(0, 0, 0, 0.4);
  opacity: 0;
  transform: translateY(10px);
  animation: option-in 0.45s cubic-bezier(0.2, 0.8, 0.2, 1) forwards;
  transition: border-color 0.2s ease, background 0.2s ease, transform 0.2s ease;
}

@keyframes option-in {
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

.option:hover {
  border-color: rgba(255, 183, 209, 0.55);
  background: linear-gradient(100deg, rgba(46, 26, 48, 0.95), rgba(20, 16, 34, 0.95));
  transform: translateX(4px);
}

.index {
  font-size: 10px;
  letter-spacing: 0.1em;
  color: var(--gold);
  opacity: 0.7;
  font-variant-numeric: tabular-nums;
}

.text {
  font-family: var(--serif);
  font-size: 15px;
  letter-spacing: 0.06em;
  color: #f6f0e7;
}

.aff {
  font-size: 11px;
  color: #ff9fc1;
  font-variant-numeric: tabular-nums;
}

.aff.minus {
  color: #8fb8ff;
}

.arrow {
  color: var(--sakura);
  opacity: 0;
  transition: opacity 0.2s ease, transform 0.2s ease;
}

.option:hover .arrow {
  opacity: 1;
  transform: translateX(2px);
}

.custom {
  width: 100%;
  padding: 10px 12px 12px;
  border-radius: 14px;
  border: 1px dashed rgba(255, 183, 209, 0.28);
  background: rgba(10, 13, 26, 0.72);
  backdrop-filter: blur(10px);
}

.custom-head {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-bottom: 8px;
  font-size: 10.5px;
  letter-spacing: 0.08em;
  color: rgba(255, 183, 209, 0.72);
}

.spark {
  font-size: 11px;
}

.idea {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 9px;
}

.idea-btn {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  border-radius: 99px;
  border: 1px dashed rgba(240, 209, 154, 0.34);
  background: rgba(255, 255, 255, 0.03);
  color: rgba(240, 209, 154, 0.9);
  font-size: 11px;
  letter-spacing: 0.1em;
  transition: border-color 0.2s ease, background 0.2s ease, transform 0.2s ease;
}

.idea-btn:hover:not(:disabled) {
  border-color: rgba(255, 183, 209, 0.6);
  background: rgba(255, 183, 209, 0.08);
  transform: translateY(-1px);
}

.idea-btn:disabled {
  opacity: 0.5;
  cursor: progress;
}

.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  animation: option-in 0.3s ease both;
}

.chip {
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
  padding: 6px 11px;
  border-radius: 9px;
  border: 1px solid rgba(255, 183, 209, 0.22);
  background: linear-gradient(120deg, rgba(46, 26, 48, 0.7), rgba(20, 16, 34, 0.7));
  max-width: 100%;
  text-align: left;
  transition: border-color 0.2s ease, transform 0.2s ease;
}

.chip:hover:not(:disabled) {
  border-color: rgba(255, 183, 209, 0.6);
  transform: translateY(-1px);
}

.chip:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.tone {
  flex: none;
  font-size: 9px;
  letter-spacing: 0.14em;
  color: var(--gold);
  opacity: 0.75;
}

.chip-text {
  font-family: var(--serif);
  font-size: 12.5px;
  line-height: 1.5;
  color: #f5efe5;
  white-space: normal;
}

.custom-row {
  display: flex;
  gap: 8px;
  align-items: stretch;
}

.custom-input {
  flex: 1;
  resize: none;
  padding: 8px 12px;
  border-radius: 10px;
  border: 1px solid rgba(247, 241, 232, 0.14);
  background: rgba(4, 7, 14, 0.6);
  color: var(--cream);
  font-size: 13px;
  line-height: 1.6;
  outline: none;
  transition: border-color 0.2s ease;
}

.custom-input:focus {
  border-color: rgba(255, 183, 209, 0.55);
}

.send {
  padding: 0 18px;
  border-radius: 10px;
  font-size: 12px;
  letter-spacing: 0.1em;
  color: #2a1020;
  background: linear-gradient(120deg, rgba(255, 123, 168, 0.92), rgba(255, 183, 209, 0.8));
  transition: opacity 0.2s ease, transform 0.2s ease;
  white-space: nowrap;
}

.send:hover:not(:disabled) {
  transform: translateY(-1px);
}

.send:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.hint {
  font-size: 9.5px;
  letter-spacing: 0.2em;
  color: rgba(247, 241, 232, 0.3);
}

@media (max-width: 760px) {
  .option {
    padding: 11px 14px;
    grid-template-columns: 26px 1fr auto;
  }
  .arrow {
    display: none;
  }
  .text {
    font-size: 13.5px;
  }
  .custom-row {
    flex-direction: column;
  }
  .send {
    padding: 9px 14px;
  }
}
</style>
