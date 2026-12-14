<template>
  <div class="overlay" @click.self="$emit('close')">
    <div class="panel story-panel">
      <header>
        <div>
          <h2>物语选择</h2>
          <p class="hint">每一个故事，都是一段可以自己走下去的相遇</p>
        </div>
        <button class="btn ghost small" @click="$emit('close')">关闭</button>
      </header>

      <div class="body scroll">
        <button
          v-for="item in stories"
          :key="item.id"
          class="card"
          :class="{ current: item.id === current }"
          @mouseenter="hover"
          @click="choose(item.id)"
        >
          <div class="card-main">
            <div class="card-top">
              <span class="title">{{ item.title }}</span>
              <span v-if="item.character" class="who">{{ item.character }}</span>
              <span v-if="item.id === current" class="badge">当前</span>
              <span v-if="item.ending" class="badge alt" title="玩到任何地方都可以让 AI 收束成结局">结局生成</span>
            </div>
            <p class="subtitle">{{ item.subtitle || item.tagline || "……" }}</p>
            <p v-if="item.tagline && item.subtitle" class="tagline">{{ item.tagline }}</p>
          </div>
          <div class="card-foot">
            <span>{{ item.nodes }} 幕</span>
            <span class="go">开始 ›</span>
          </div>
        </button>

        <p class="note">
          故事里的选项都可以自由发挥：写下你自己的举动，AI 会顺着你的选择继续写下去。
          每个剧本的立绘、音色与角色设定都是独立的。
        </p>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { audio } from "@/composables/useAudio";
import type { StorySummary } from "@/types";

defineProps<{
  stories: StorySummary[];
  current: string;
}>();

const emit = defineEmits<{ close: []; select: [id: string] }>();

function hover() {
  audio.playCue("hover");
}

function choose(id: string) {
  audio.playCue("confirm");
  emit("select", id);
}
</script>

<style scoped>
.story-panel {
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
  margin-top: 10px;
  padding-right: 8px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 16px 18px 12px;
  border-radius: 16px;
  text-align: left;
  border: 1px solid rgba(240, 209, 154, 0.16);
  background: linear-gradient(100deg, rgba(20, 26, 46, 0.9), rgba(12, 16, 30, 0.9));
  transition: border-color 0.2s ease, transform 0.2s ease, background 0.2s ease;
}

.card:hover {
  border-color: rgba(255, 183, 209, 0.55);
  background: linear-gradient(100deg, rgba(44, 26, 46, 0.95), rgba(18, 16, 32, 0.95));
  transform: translateY(-2px);
}

.card.current {
  border-color: rgba(255, 183, 209, 0.4);
  background: linear-gradient(100deg, rgba(46, 28, 48, 0.9), rgba(16, 16, 30, 0.9));
}

.card-top {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.title {
  font-family: var(--serif);
  font-size: 16px;
  letter-spacing: 0.08em;
  color: #fff6ef;
}

.who {
  padding: 2px 9px;
  border-radius: 99px;
  font-size: 9.5px;
  letter-spacing: 0.14em;
  color: var(--gold);
  border: 1px solid rgba(240, 209, 154, 0.24);
}

.badge {
  padding: 2px 9px;
  border-radius: 99px;
  font-size: 9.5px;
  letter-spacing: 0.14em;
  color: #2a1020;
  background: linear-gradient(120deg, rgba(255, 123, 168, 0.9), rgba(255, 183, 209, 0.8));
}

/* 「结局生成」: an outline tag, so it reads as a capability, not a status. */
.badge.alt {
  color: var(--gold);
  background: transparent;
  border: 1px solid rgba(240, 209, 154, 0.34);
}

.subtitle {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.7;
  color: rgba(247, 241, 232, 0.66);
}

.tagline {
  margin: 0;
  font-family: var(--serif);
  font-size: 11px;
  letter-spacing: 0.12em;
  color: rgba(255, 183, 209, 0.62);
}

.card-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 10px;
  letter-spacing: 0.16em;
  color: rgba(247, 241, 232, 0.35);
}

.go {
  color: var(--sakura);
  opacity: 0;
  transition: opacity 0.2s ease;
}

.card:hover .go {
  opacity: 1;
}

.note {
  margin: 8px 2px 0;
  font-size: 10.5px;
  line-height: 1.8;
  color: rgba(247, 241, 232, 0.38);
}
</style>
