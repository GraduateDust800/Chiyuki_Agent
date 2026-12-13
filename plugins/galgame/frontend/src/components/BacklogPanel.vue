<template>
  <div class="overlay" @click.self="$emit('close')">
    <div class="panel log">
      <header>
        <div>
          <h2>对话记录</h2>
          <p class="hint">{{ entries.length }} 条回声</p>
        </div>
        <button class="btn ghost small" @click="$emit('close')">关闭</button>
      </header>
      <div class="list scroll">
        <div
          v-for="(entry, index) in entries"
          :key="index"
          class="row"
          :class="entry.role"
        >
          <div class="meta">
            <span class="who">{{ entry.role === "user" ? "你" : entry.speaker || "千雪" }}</span>
            <span class="emo" v-if="entry.emotion">{{ emotionLabel(entry.emotion) }}</span>
          </div>
          <p class="say">{{ entry.text }}</p>
        </div>
        <p v-if="!entries.length" class="empty">还没有任何对话喵~</p>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { emotionLabel } from "@/emotion";
import type { HistoryEntry } from "@/types";

defineProps<{ entries: HistoryEntry[] }>();
defineEmits<{ close: [] }>();
</script>

<style scoped>
.log {
  width: min(680px, 92vw);
  max-height: 78vh;
  display: flex;
  flex-direction: column;
  padding: 22px 24px 18px;
}

header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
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

.list {
  margin-top: 14px;
  padding-right: 8px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.row {
  padding: 10px 14px;
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.03);
  border-left: 2px solid rgba(240, 209, 154, 0.35);
}

.row.user {
  border-left-color: rgba(255, 183, 209, 0.6);
  background: rgba(255, 183, 209, 0.07);
}

.meta {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 5px;
}

.who {
  font-size: 10.5px;
  letter-spacing: 0.16em;
  color: var(--gold);
}

.row.user .who {
  color: var(--sakura);
}

.emo {
  font-size: 9px;
  letter-spacing: 0.1em;
  color: rgba(247, 241, 232, 0.3);
}

.say {
  margin: 0;
  font-family: var(--serif);
  font-size: 14px;
  line-height: 1.85;
  color: rgba(247, 241, 232, 0.9);
  white-space: pre-wrap;
}

.empty {
  text-align: center;
  color: var(--faint);
  font-size: 13px;
  padding: 40px 0;
}
</style>
