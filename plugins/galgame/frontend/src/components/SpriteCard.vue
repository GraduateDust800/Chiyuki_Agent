<template>
  <div
    class="sprite"
    :class="{ empty: !url, loading }"
    :title="name ? `${name} · ${emotionLabel}` : emotionLabel"
  >
    <transition name="sprite-fade">
      <img v-if="url" :key="url" :src="url" :alt="name" class="bust" />
    </transition>

    <div v-if="!url" class="placeholder">
      <span class="ph-ears">🐾</span>
      <span class="ph-title">{{ loading ? "正在绘制立绘" : "立绘尚未生成" }}</span>
      <span class="ph-sub">{{ loading ? "image_gen 正在作画…" : "首次出现时才会生成" }}</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from "vue";
import { emotionLabel as labelOf } from "@/emotion";

const props = defineProps<{
  url: string;
  emotion: string;
  loading: boolean;
  name: string;
  gradient: string;
}>();

const emotionLabel = computed(() => labelOf(props.emotion) || "平静");
</script>

<style scoped>
/* A keyed-out bust standing in the bottom-left corner of the dialogue box,
   Senren-Banka style: no card, no frame, no background — the transparent PNG
   is simply planted on the stage and the box slides to the right of her.
   --bust-w is set on .stage (GameStage.vue) so the dialog padding can share it. */
.sprite {
  position: absolute;
  left: calc(50% - min(590px, 47vw) + 2px);
  bottom: 0;
  width: var(--bust-w, min(30vh, 19vw, 260px));
  height: calc(var(--bust-w, min(30vh, 19vw, 260px)) * 1.5);
  z-index: 22;
  pointer-events: none;
  display: flex;
  align-items: flex-end;
  justify-content: flex-start;
  animation: rise 0.7s cubic-bezier(0.2, 0.8, 0.2, 1) both;
}

@keyframes rise {
  from {
    opacity: 0;
    transform: translateY(26px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

.bust {
  width: 100%;
  height: 100%;
  object-fit: contain;
  object-position: bottom left;
  filter: drop-shadow(0 18px 38px rgba(0, 0, 0, 0.42))
    drop-shadow(0 2px 6px rgba(0, 0, 0, 0.32));
  transition: filter 0.4s ease;
}

.sprite-fade-enter-active,
.sprite-fade-leave-active {
  transition: opacity 0.55s ease;
}

.sprite-fade-enter-from,
.sprite-fade-leave-to {
  opacity: 0;
}

.placeholder {
  width: 78%;
  height: 58%;
  margin-bottom: 6px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 12px 8px;
  text-align: center;
  border-radius: 999px 999px 26px 26px;
  border: 1px dashed rgba(240, 209, 154, 0.18);
  background: radial-gradient(
    circle at 50% 32%,
    rgba(255, 183, 209, 0.13),
    rgba(255, 183, 209, 0.03) 72%
  );
}

.ph-ears {
  font-size: 26px;
  opacity: 0.5;
}

.ph-title {
  font-family: var(--serif);
  font-size: 11.5px;
  line-height: 1.5;
  letter-spacing: 0.12em;
  color: rgba(247, 241, 232, 0.7);
}

.ph-sub {
  font-size: 9px;
  letter-spacing: 0.1em;
  color: rgba(247, 241, 232, 0.35);
}

@media (max-width: 760px) {
  .sprite {
    left: calc(3vw + 2px);
  }
  .ph-sub {
    display: none;
  }
}
</style>
