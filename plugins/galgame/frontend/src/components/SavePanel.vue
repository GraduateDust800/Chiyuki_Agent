<template>
  <div class="overlay" @click.self="$emit('close')">
    <div class="panel saves">
      <header>
        <div>
          <h2>{{ mode === "save" ? "保存进度" : "读取存档" }}</h2>
          <p class="hint">
            {{ mode === "save" ? "选一个位置写下此刻" : "从某一页继续故事" }}
          </p>
        </div>
        <button class="btn ghost small" @click="$emit('close')">关闭</button>
      </header>

      <div class="grid scroll">
        <div
          v-for="slot in slots"
          :key="slot.id"
          class="slot"
          :class="{ filled: !!slot.data, auto: slot.id === 'auto' }"
          @click="onSlot(slot)"
        >
          <div class="slot-head">
            <span class="slot-name">{{ slot.id === "auto" ? "自动" : `存档 ${slot.id}` }}</span>
            <span v-if="slot.data" class="time">{{ prettyTime(slot.data.updated_at) }}</span>
          </div>
          <p class="preview">{{ slot.data?.preview || "（空白的一页）" }}</p>
          <div class="slot-foot">
            <span v-if="slot.data" class="aff">好感 {{ slot.data.affection ?? 0 }}</span>
            <span v-if="slot.data" class="line">第 {{ slot.data.line ?? 0 }} 幕</span>
            <button
              v-if="slot.data && slot.id !== 'auto'"
              class="del"
              @click.stop="$emit('delete', slot.id)"
            >
              删除
            </button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from "vue";
import type { SaveSummary } from "@/types";

const props = defineProps<{
  mode: "save" | "load";
  saves: SaveSummary[];
}>();

const emit = defineEmits<{
  close: [];
  save: [slot: string];
  load: [slot: string];
  delete: [slot: string];
}>();

const slots = computed(() => {
  const bySlot = new Map(props.saves.map((item) => [item.slot, item]));
  const ids = ["auto", "1", "2", "3", "4", "5", "6", "7", "8", "9"];
  return ids.map((id) => ({ id, data: bySlot.get(id) as SaveSummary | undefined }));
});

function onSlot(slot: { id: string; data?: SaveSummary }) {
  if (props.mode === "save") {
    if (slot.id === "auto") return;
    emit("save", slot.id);
  } else if (slot.data) {
    emit("load", slot.id);
  }
}

function prettyTime(value?: string): string {
  if (!value) return "";
  const date = new Date(value.replace(/(\+|\-)(\d{2})(\d{2})$/, "$1$2:$3"));
  if (Number.isNaN(date.getTime())) return value.slice(5, 16).replace("T", " ");
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(
    date.getMinutes()
  )}`;
}
</script>

<style scoped>
.saves {
  width: min(820px, 94vw);
  max-height: 84vh;
  display: flex;
  flex-direction: column;
  padding: 22px 24px 20px;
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

.grid {
  margin-top: 16px;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  padding-right: 6px;
}

.slot {
  position: relative;
  padding: 12px 14px;
  border-radius: 14px;
  border: 1px solid rgba(255, 255, 255, 0.07);
  background: rgba(255, 255, 255, 0.025);
  cursor: pointer;
  transition: border-color 0.2s ease, background 0.2s ease, transform 0.2s ease;
  min-height: 92px;
  display: flex;
  flex-direction: column;
}

.slot:hover {
  border-color: rgba(255, 183, 209, 0.45);
  background: rgba(255, 183, 209, 0.06);
  transform: translateY(-1px);
}

.slot.auto {
  grid-column: span 2;
  background: rgba(240, 209, 154, 0.05);
  border-color: rgba(240, 209, 154, 0.22);
}

.slot-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
}

.slot-name {
  font-size: 11px;
  letter-spacing: 0.18em;
  color: var(--gold);
}

.time {
  font-size: 9.5px;
  color: var(--faint);
  font-variant-numeric: tabular-nums;
}

.preview {
  margin: 10px 0 8px;
  flex: 1;
  font-family: var(--serif);
  font-size: 12.5px;
  line-height: 1.7;
  color: rgba(247, 241, 232, 0.72);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.slot-foot {
  display: flex;
  align-items: center;
  gap: 12px;
  font-size: 9.5px;
  letter-spacing: 0.1em;
  color: rgba(247, 241, 232, 0.35);
}

.del {
  margin-left: auto;
  font-size: 9.5px;
  color: rgba(255, 160, 170, 0.6);
  padding: 2px 6px;
  border-radius: 6px;
}

.del:hover {
  background: rgba(255, 120, 140, 0.14);
  color: #ffb0b8;
}

@media (max-width: 640px) {
  .grid {
    grid-template-columns: 1fr;
  }
}
</style>
