<template>
  <div
    class="sprite"
    :class="[`pos-${position}`, { empty: !url, loading, speaking }]"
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
  speaking: boolean;
  /** Stage slot: left / center / right (Yuzu-style). */
  position: string;
}>();

const emotionLabel = computed(() => labelOf(props.emotion) || "平静");
</script>

<style scoped>
/* A keyed-out standing sprite planted on the stage, Yuzu-style: the dialogue
   box overlays her lower body; the speaker is lit, listeners stand dimmed on
   their slot. --sprite-h is set on .stage (GameStage.vue). */
.sprite {
  position: absolute;
  bottom: 0;
  height: var(--sprite-h, min(64vh, 52vw));
  aspect-ratio: 896 / 1152;
  z-index: 16;
  pointer-events: none;
  display: flex;
  align-items: flex-end;
  justify-content: center;
  animation: rise 0.7s cubic-bezier(0.2, 0.8, 0.2, 1) both;
  transition: left 0.7s cubic-bezier(0.3, 0.7, 0.3, 1),
    right 0.7s cubic-bezier(0.3, 0.7, 0.3, 1);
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

.pos-left {
  left: clamp(6px, 3.5vw, 56px);
}
.pos-center {
  left: 50%;
  margin-left: calc(var(--sprite-h, min(64vh, 52vw)) * -0.389);
}
.pos-right {
  right: clamp(6px, 3.5vw, 56px);
}

.bust {
  width: 100%;
  height: 100%;
  object-fit: contain;
  object-position: bottom center;
  filter: brightness(0.6) saturate(0.82)
    drop-shadow(0 18px 38px rgba(0, 0, 0, 0.42))
    drop-shadow(0 2px 6px rgba(0, 0, 0, 0.32));
  transition: filter 0.45s ease;
  /* Idle breathing: a slow, small bob so she never looks like a sticker. */
  animation: breathe 4.6s ease-in-out infinite;
}

.speaking .bust {
  filter: none
    drop-shadow(0 18px 38px rgba(0, 0, 0, 0.42))
    drop-shadow(0 2px 6px rgba(0, 0, 0, 0.32));
}

@keyframes breathe {
  0%,
  100% {
    transform: translateY(0);
  }
  50% {
    transform: translateY(-0.7%);
  }
}

.sprite-fade-enter-active,
.sprite-fade-leave-active {
  transition: opacity 0.4s ease;
}
.sprite-fade-enter-from,
.sprite-fade-leave-to {
  opacity: 0;
}

.placeholder {
  width: 58%;
  height: 52%;
  margin-bottom: 4px;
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
  .ph-sub {
    display: none;
  }
}
</style>
