<template>
  <div class="overlay" @click.self="$emit('close')">
    <div class="panel gallery">
      <header>
        <div>
          <h2>绘卷回廊</h2>
          <p class="hint">image_gen 为这部绘卷画下的每一幕 · {{ items.length }} 张</p>
        </div>
        <button class="btn ghost small" @click="$emit('close')">关闭</button>
      </header>

      <div class="grid scroll">
        <button
          v-for="item in items"
          :key="item.name"
          class="thumb"
          @click="preview = item.url"
        >
          <img :src="item.url" :alt="item.name" loading="lazy" />
        </button>
        <p v-if="!items.length" class="empty">还没有画下任何一幕喵~</p>
      </div>
    </div>

    <transition name="fade">
      <div v-if="preview" class="lightbox" @click="preview = ''">
        <img :src="preview" alt="preview" />
      </div>
    </transition>
  </div>
</template>

<script setup lang="ts">
import { ref } from "vue";

defineProps<{ items: { name: string; url: string; size: number; mtime: number }[] }>();
defineEmits<{ close: [] }>();

const preview = ref("");
</script>

<style scoped>
.gallery {
  width: min(920px, 94vw);
  max-height: 86vh;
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
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: 10px;
  padding-right: 6px;
}

.thumb {
  position: relative;
  aspect-ratio: 16 / 10;
  border-radius: 12px;
  overflow: hidden;
  border: 1px solid rgba(240, 209, 154, 0.18);
  padding: 0;
  transition: transform 0.2s ease, border-color 0.2s ease;
}

.thumb:hover {
  transform: translateY(-2px);
  border-color: rgba(255, 183, 209, 0.55);
}

.thumb img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.empty {
  grid-column: 1 / -1;
  text-align: center;
  color: var(--faint);
  padding: 50px 0;
  font-size: 13px;
}

.lightbox {
  position: fixed;
  inset: 0;
  z-index: 80;
  background: rgba(3, 5, 10, 0.9);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 4vh 4vw;
  cursor: zoom-out;
}

.lightbox img {
  max-width: 100%;
  max-height: 100%;
  border-radius: 12px;
  box-shadow: 0 30px 90px rgba(0, 0, 0, 0.7);
}
</style>
