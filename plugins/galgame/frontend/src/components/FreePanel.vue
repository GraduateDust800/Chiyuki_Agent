<template>
  <div class="free" @click.stop>
    <div class="plate">
      <span class="spark">✦</span>
      <span class="name">自由对话</span>
      <span class="rule"></span>
      <span class="turns">{{ turns }} / {{ maxTurns }}</span>
    </div>

    <div class="body scroll" ref="scrollEl" @click="finishTyping">
      <p class="narration" v-if="node.text">{{ node.text }}</p>

      <div
        v-for="(entry, index) in recent"
        :key="index"
        class="bubble"
        :class="entry.role"
      >
        <span class="who">{{ entry.role === "user" ? "你" : speaker }}</span>
        <span class="say">{{ index === typedIndex ? typedShown : entry.text }}</span>
        <span class="emo" v-if="entry.emotion && index !== typedIndex">{{ emotionLabel(entry.emotion) }}</span>
      </div>

      <div v-if="busy" class="bubble assistant thinking">
        <span class="who">{{ speaker }}</span>
        <span class="say"><i class="d"></i><i class="d"></i><i class="d"></i></span>
      </div>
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
      <span v-else class="idea-hint">没头绪的话，让 AI 帮你出几个主意</span>
    </div>

    <div class="compose">
      <input
        ref="inputEl"
        v-model="draft"
        class="field"
        :placeholder="node.placeholder || node.hint || '想对千雪说点什么…'"
        :disabled="busy"
        maxlength="300"
        @keydown.enter.prevent="send"
      />
      <button class="btn primary small send" :disabled="busy || !draft.trim()" @click="send">
        说
      </button>
      <button class="btn ghost small" @click="leave">继续剧情 →</button>
    </div>
    <div class="foot hint">Enter 发送 · 说完了可以继续剧情</div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { audio } from "@/composables/useAudio";
import { useTypewriter } from "@/composables/useTypewriter";
import { emotionLabel } from "@/emotion";
import type { HistoryEntry, StoryNode, SuggestedAction } from "@/types";

const props = withDefaults(
  defineProps<{
    node: StoryNode;
    entries: HistoryEntry[];
    busy: boolean;
    turns: number;
    maxTurns: number;
    speaker: string;
    canSuggest?: boolean;
    suggestions?: SuggestedAction[];
    suggestBusy?: boolean;
  }>(),
  { canSuggest: false, suggestions: () => [], suggestBusy: false }
);

const emit = defineEmits<{
  submit: [text: string];
  leave: [];
  suggest: [];
}>();

const draft = ref("");
const inputEl = ref<HTMLInputElement | null>(null);
const scrollEl = ref<HTMLElement | null>(null);

const recent = computed(() => props.entries.slice(-8));

// The heroine's newest reply types itself out, so the exchange always reads
// "you said …" then "she answered …" instead of both bubbles landing at once.
const typedIndex = ref(-1);
const { shown: typedShown, type: typeReply, finish: finishTyping } = useTypewriter();
let known = 0;

watch(
  () => props.entries.length,
  () => {
    const length = props.entries.length;
    const grew = length > known;
    known = length;
    if (!grew) {
      typedIndex.value = -1;
      return;
    }
    const last = props.entries[length - 1];
    if (!last || last.role !== "assistant" || !last.text) {
      typedIndex.value = -1;
      return;
    }
    typedIndex.value = recent.value.length - 1;
    typeReply(last.text, 46, undefined, () => {
      typedIndex.value = -1;
    });
    scrollDown();
  }
);

function requestSuggest() {
  if (props.busy || props.suggestBusy) return;
  emit("suggest");
}

function useSuggestion(item: SuggestedAction) {
  const text = String(item.text || "").trim();
  if (!text || props.busy) return;
  audio.playCue("confirm", { volume: 0.8 });
  emit("submit", text);
}

function send() {
  const text = draft.value.trim();
  if (!text || props.busy) return;
  draft.value = "";
  audio.playCue("click");
  emit("submit", text);
}

function leave() {
  audio.playCue("select");
  emit("leave");
}

function scrollDown() {
  nextTick(() => {
    const el = scrollEl.value;
    if (el) el.scrollTop = el.scrollHeight;
  });
}

watch(() => props.entries.length, scrollDown);
watch(() => props.busy, scrollDown);

onMounted(() => {
  scrollDown();
  inputEl.value?.focus();
});
</script>

<style scoped>
.free {
  width: min(1180px, 94vw);
  margin: 0 auto;
  padding: 22px clamp(18px, 3vw, 38px) 16px;
  border-radius: 24px;
  background: linear-gradient(180deg, rgba(13, 18, 34, 0.94), rgba(8, 12, 24, 0.96));
  border: 1px solid rgba(240, 209, 154, 0.28);
  box-shadow: 0 30px 80px rgba(0, 0, 0, 0.6);
  backdrop-filter: blur(16px);
  -webkit-backdrop-filter: blur(16px);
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

.plate {
  display: flex;
  align-items: center;
  gap: 10px;
}

.spark {
  font-size: 10px;
  color: var(--sakura);
}

.name {
  font-family: var(--serif);
  font-size: 15px;
  letter-spacing: 0.2em;
  color: var(--gold);
}

.rule {
  flex: 1;
  height: 1px;
  background: linear-gradient(90deg, rgba(240, 209, 154, 0.32), transparent);
}

.turns {
  font-size: 10px;
  letter-spacing: 0.14em;
  color: var(--faint);
}

.body {
  max-height: 34vh;
  min-height: 96px;
  margin: 12px 0 14px;
  padding-right: 6px;
  display: flex;
  flex-direction: column;
  gap: 9px;
}

.narration {
  margin: 0 0 4px;
  font-family: var(--serif);
  font-size: 13px;
  line-height: 1.8;
  color: rgba(247, 241, 232, 0.55);
  font-style: italic;
}

.bubble {
  display: flex;
  align-items: baseline;
  gap: 9px;
  padding: 8px 12px;
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.03);
  border: 1px solid rgba(255, 255, 255, 0.05);
  animation: pop 0.25s ease both;
}

@keyframes pop {
  from {
    opacity: 0;
    transform: translateY(4px);
  }
}

.bubble.user {
  align-self: flex-end;
  background: rgba(255, 183, 209, 0.1);
  border-color: rgba(255, 183, 209, 0.22);
  max-width: 84%;
}

.who {
  flex: none;
  font-size: 10px;
  letter-spacing: 0.12em;
  color: var(--gold);
  opacity: 0.8;
}

.bubble.user .who {
  color: var(--sakura);
}

.say {
  font-family: var(--serif);
  font-size: 14.5px;
  line-height: 1.7;
  color: #f5efe5;
  white-space: pre-wrap;
}

.emo {
  margin-left: auto;
  font-size: 9px;
  letter-spacing: 0.1em;
  color: rgba(247, 241, 232, 0.3);
}

.thinking .say {
  display: inline-flex;
  gap: 4px;
  align-items: center;
  padding: 4px 0;
}

.d {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--sakura);
  opacity: 0.4;
  animation: pulse 1.2s ease-in-out infinite;
}

.d:nth-child(2) {
  animation-delay: 0.15s;
}

.d:nth-child(3) {
  animation-delay: 0.3s;
}

@keyframes pulse {
  50% {
    opacity: 1;
    transform: translateY(-2px);
  }
}

.idea {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}

.idea-btn {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 7px 14px;
  border-radius: 99px;
  border: 1px dashed rgba(240, 209, 154, 0.34);
  background: rgba(255, 255, 255, 0.03);
  color: rgba(240, 209, 154, 0.9);
  font-size: 11.5px;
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
  gap: 7px;
  animation: pop 0.28s ease both;
}

.chip {
  display: inline-flex;
  align-items: baseline;
  gap: 7px;
  padding: 7px 12px;
  border-radius: 10px;
  border: 1px solid rgba(255, 183, 209, 0.22);
  background: linear-gradient(120deg, rgba(46, 26, 48, 0.75), rgba(20, 16, 34, 0.75));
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
  font-size: 13px;
  line-height: 1.5;
  color: #f5efe5;
  white-space: normal;
}

.idea-hint {
  font-size: 10px;
  letter-spacing: 0.1em;
  color: rgba(247, 241, 232, 0.3);
}

.compose {
  display: flex;
  gap: 8px;
  align-items: center;
}

.field {
  flex: 1;
  min-width: 0;
  padding: 12px 16px;
  border-radius: 12px;
  background: rgba(4, 7, 14, 0.7);
  border: 1px solid rgba(240, 209, 154, 0.2);
  color: var(--cream);
  font-size: 14px;
  outline: none;
  transition: border-color 0.2s ease;
}

.field:focus {
  border-color: rgba(255, 183, 209, 0.55);
}

.field::placeholder {
  color: rgba(247, 241, 232, 0.3);
}

.send {
  padding: 10px 18px;
}

.foot {
  margin-top: 9px;
}

@media (max-width: 760px) {
  .free {
    width: 96vw;
    padding: 16px 14px 12px;
  }
  .body {
    max-height: 30vh;
  }
  .compose {
    flex-wrap: wrap;
  }
  .field {
    flex: 1 1 100%;
  }
}
</style>
