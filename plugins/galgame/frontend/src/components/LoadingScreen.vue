<template>
  <div class="loading" :class="{ leaving }">
    <!-- 猫影之下的光 -->
    <div class="under">
      <div class="glow glow-a"></div>
      <div class="glow glow-b"></div>
      <div class="glow glow-c"></div>
      <div class="bokeh" v-for="b in bokeh" :key="b.id" :style="b.style"></div>
      <div class="cat-mark">🐾</div>
    </div>

    <!-- 黑幕：被猫头形状的洞裁开 -->
    <svg class="svg-defs" width="0" height="0" aria-hidden="true">
      <defs>
        <mask id="galCatMask" maskContentUnits="objectBoundingBox">
          <rect width="1" height="1" fill="white" />
          <g :transform="maskTransform">
            <path :d="CAT_PATH" fill="black" />
            <g :opacity="faceOpacity">
              <ellipse cx="0.417" cy="0.715" rx="0.027" ry="0.043" fill="white" />
              <ellipse cx="0.583" cy="0.715" rx="0.027" ry="0.043" fill="white" />
              <circle cx="0.409" cy="0.700" r="0.007" fill="black" />
              <circle cx="0.575" cy="0.700" r="0.007" fill="black" />
              <path d="M 0.488,0.772 L 0.512,0.772 L 0.5,0.792 Z" fill="white" />
            </g>
          </g>
        </mask>
      </defs>
    </svg>
    <div class="curtain"></div>

    <!-- 飘落的樱花 -->
    <div class="petals" aria-hidden="true">
      <span
        v-for="p in petals"
        :key="p.id"
        class="petal"
        :style="{
          left: p.left + '%',
          width: p.size + 'px',
          height: p.size * 0.72 + 'px',
          animationDuration: p.duration + 's',
          animationDelay: p.delay + 's',
        }"
      ></span>
    </div>

    <!-- 加载信息 -->
    <div class="card" :class="{ gone: cardGone }">
      <div class="brand">
        <span class="paw">🐾</span>
        <div>
          <div class="brand-title">猫宫千雪</div>
          <div class="brand-sub">缘结绘卷 · VISUAL NOVEL</div>
        </div>
      </div>

      <div class="meter">
        <div class="meter-bar">
          <div class="meter-fill" :style="{ width: smooth.toFixed(1) + '%' }"></div>
          <div class="meter-shine" :style="{ left: smooth.toFixed(1) + '%' }"></div>
        </div>
        <div class="meter-meta">
          <span class="status">{{ statusText }}</span>
          <span class="pct">{{ Math.floor(smooth) }}%</span>
        </div>
      </div>

      <div class="tips">
        <span>{{ tip }}</span>
      </div>

      <div class="foot">
        <span class="dot"></span>
        <span>{{ audioMode }}</span>
      </div>
    </div>

    <div class="flash" :style="{ opacity: flash }"></div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { audio } from "@/composables/useAudio";

const props = defineProps<{
  progress: number;
  ready: boolean;
  status?: string;
  audioMode?: string;
}>();

const emit = defineEmits<{ complete: [] }>();

const CAT_PATH =
  "M 0.26,1.02 C 0.245,0.86 0.255,0.745 0.285,0.675 " +
  "L 0.205,0.40 L 0.395,0.525 " +
  "C 0.455,0.492 0.545,0.492 0.605,0.525 " +
  "L 0.795,0.40 L 0.715,0.675 " +
  "C 0.745,0.745 0.755,0.86 0.74,1.02 Z";

const CX = 0.5;
const CY = 0.79;

const smooth = ref(0);
const maskY = ref(1.35);
const maskScale = ref(0.62);
const cardGone = ref(false);
const faceOpacity = ref(1);
const leaving = ref(false);
const flash = ref(0);

const TIPS = [
  "茶已经泡好了，就等主人回来。",
  "今天的晚风，很适合坐在廊下。",
  "樱花开到第十七朵的时候，我就听见脚步声了。",
  "绘卷会自动为每一幕画画，请稍等一会儿喵~",
  "按空格或点击可以继续对话。",
];

const tips = ref(TIPS[Math.floor(Math.random() * TIPS.length)]);
const tip = computed(() => tips.value);
const statusText = computed(() => props.status || "唤醒千雪");

const bokeh = Array.from({ length: 9 }, (_, i) => ({
  id: i,
  style: {
    left: 6 + Math.random() * 88 + "%",
    top: 45 + Math.random() * 50 + "%",
    width: 6 + Math.random() * 22 + "px",
    height: 6 + Math.random() * 22 + "px",
    opacity: 0.18 + Math.random() * 0.4,
  },
}));

const petals = Array.from({ length: 18 }, (_, i) => ({
  id: i,
  left: Math.random() * 100,
  size: 7 + Math.random() * 9,
  duration: 9 + Math.random() * 8,
  delay: -Math.random() * 14,
}));

const maskTransform = computed(
  () =>
    `translate(${CX}, ${maskY.value}) scale(${maskScale.value}) translate(${-CX}, ${-CY})`
);

let raf = 0;
let started = false;

function animate(from: number, to: number, ms: number, apply: (v: number) => void) {
  return new Promise<void>((resolve) => {
    const start = performance.now();
    const tick = (now: number) => {
      const t = Math.min(1, (now - start) / ms);
      apply(from + (to - from) * t);
      if (t < 1) raf = requestAnimationFrame(tick);
      else resolve();
    };
    raf = requestAnimationFrame(tick);
  });
}

const easeOutBack = (t: number) => {
  const c1 = 1.70158;
  const c3 = c1 + 1;
  return 1 + c3 * Math.pow(t - 1, 3) + c1 * Math.pow(t - 1, 2);
};

async function runSequence() {
  if (started) return;
  started = true;
  audio.playCue("start");

  // 猫耳先从屏幕下方探出来（整个猫头约 1/3 屏高）
  maskScale.value = 0.62;
  const from = 1.35;
  const to = 0.86;
  await new Promise<void>((resolve) => {
    const t0 = performance.now();
    const tick = (now: number) => {
      const t = Math.min(1, (now - t0) / 720);
      maskY.value = from + (to - from) * easeOutBack(t);
      if (t < 1) raf = requestAnimationFrame(tick);
      else resolve();
    };
    raf = requestAnimationFrame(tick);
  });

  await new Promise((r) => window.setTimeout(r, 520));
  cardGone.value = true;
  leaving.value = true;
  audio.playCue("confirm");

  // 猫影吞没整个画面
  faceOpacity.value = 0;
  await Promise.all([
    animate(0.62, 95, 820, (v) => (maskScale.value = v)),
    animate(0, 0.88, 640, (v) => {
      flash.value = v;
    }),
  ]);
  maskY.value = -2.2;
  await new Promise((r) => window.setTimeout(r, 120));
  emit("complete");
}

onMounted(() => {
  const t0 = performance.now();
  const tick = (now: number) => {
    const target = Math.max(0, Math.min(100, props.progress));
    const dt = (now - t0) / 1000;
    const eased = target * (1 - Math.exp(-dt * 2.4));
    smooth.value += (Math.min(target, Math.max(eased, smooth.value)) - smooth.value) * 0.1;
    if (props.ready && (smooth.value > 97 || dt > 2.6)) {
      smooth.value = 100;
      void runSequence();
      return;
    }
    raf = requestAnimationFrame(tick);
  };
  raf = requestAnimationFrame(tick);
});

watch(
  () => props.ready,
  (ready) => {
    if (ready) tips.value = TIPS[Math.floor(Math.random() * TIPS.length)];
  }
);

onUnmounted(() => {
  if (raf) cancelAnimationFrame(raf);
});
</script>

<style scoped>
.loading {
  position: fixed;
  inset: 0;
  z-index: 999;
  overflow: hidden;
  background: #04060d;
}

.loading.leaving {
  pointer-events: none;
}

.under {
  position: absolute;
  inset: 0;
  background:
    radial-gradient(ellipse 70% 55% at 50% 88%, #fff6fa 0%, #ffe0ec 30%, #ffb7d1 52%, rgba(109, 53, 80, 0.9) 78%, #241428 100%),
    linear-gradient(160deg, #241428 0%, #4a2a44 50%, #6d3550 100%);
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
}

.glow {
  position: absolute;
  border-radius: 50%;
  filter: blur(70px);
  opacity: 0.75;
}

.glow-a {
  width: 60vw;
  height: 60vw;
  left: 20%;
  bottom: -34%;
  background: rgba(255, 236, 244, 0.55);
  animation: drift 9s ease-in-out infinite alternate;
}

.glow-b {
  width: 34vw;
  height: 34vw;
  right: 4%;
  bottom: -4%;
  background: rgba(240, 209, 154, 0.3);
  animation: drift 11s ease-in-out infinite alternate-reverse;
}

.glow-c {
  width: 30vw;
  height: 30vw;
  left: -6%;
  top: 12%;
  background: rgba(160, 120, 220, 0.28);
  animation: drift 13s ease-in-out infinite alternate;
}

.bokeh {
  position: absolute;
  border-radius: 50%;
  background: rgba(255, 255, 255, 0.5);
  filter: blur(3px);
}

.cat-mark {
  font-size: 120px;
  opacity: 0.22;
  filter: blur(1px);
}

@keyframes drift {
  from {
    transform: translate3d(0, 0, 0) scale(1);
  }
  to {
    transform: translate3d(3vw, -4vh, 0) scale(1.12);
  }
}

.svg-defs {
  position: absolute;
}

.curtain {
  position: absolute;
  inset: 0;
  background:
    radial-gradient(circle at 50% 120%, rgba(255, 183, 209, 0.1), transparent 60%),
    linear-gradient(180deg, #05070f 0%, #080b17 60%, #05070f 100%);
  -webkit-mask: url(#galCatMask);
  mask: url(#galCatMask);
  filter: blur(1.2px);
}

.petals {
  position: absolute;
  inset: 0;
  pointer-events: none;
}

.petal {
  position: absolute;
  top: -8vh;
  border-radius: 60% 40% 55% 45% / 55% 55% 45% 45%;
  background: linear-gradient(140deg, #ffd9e6, #ff9fc1);
  opacity: 0.55;
  animation-name: fall;
  animation-timing-function: linear;
  animation-iteration-count: infinite;
  filter: drop-shadow(0 0 6px rgba(255, 160, 195, 0.35));
}

@keyframes fall {
  0% {
    transform: translate3d(0, -10vh, 0) rotate(0deg);
    opacity: 0;
  }
  12% {
    opacity: 0.6;
  }
  100% {
    transform: translate3d(6vw, 112vh, 0) rotate(320deg);
    opacity: 0;
  }
}

.card {
  position: absolute;
  left: 50%;
  top: 50%;
  transform: translate(-50%, -50%);
  width: min(520px, 82vw);
  padding: 26px 30px 22px;
  border-radius: 24px;
  border: 1px solid rgba(240, 209, 154, 0.16);
  background: rgba(9, 13, 26, 0.55);
  backdrop-filter: blur(14px);
  -webkit-backdrop-filter: blur(14px);
  transition: opacity 0.5s ease, transform 0.5s ease;
}

.card.gone {
  opacity: 0;
  transform: translate(-50%, -50%) scale(0.96);
}

.brand {
  display: flex;
  align-items: center;
  gap: 14px;
  margin-bottom: 22px;
}

.paw {
  font-size: 26px;
  filter: drop-shadow(0 0 12px rgba(255, 183, 209, 0.6));
}

.brand-title {
  font-family: var(--serif);
  font-size: 24px;
  letter-spacing: 0.18em;
  color: var(--cream);
}

.brand-sub {
  margin-top: 4px;
  font-size: 10px;
  letter-spacing: 0.32em;
  color: var(--gold);
  opacity: 0.8;
}

.meter-bar {
  position: relative;
  height: 3px;
  border-radius: 99px;
  background: rgba(247, 241, 232, 0.12);
  overflow: hidden;
}

.meter-fill {
  height: 100%;
  border-radius: 99px;
  background: linear-gradient(90deg, rgba(240, 209, 154, 0.85), #ff9fc1);
  box-shadow: 0 0 16px rgba(255, 159, 193, 0.7);
  transition: width 0.16s linear;
}

.meter-shine {
  position: absolute;
  top: -6px;
  width: 2px;
  height: 16px;
  background: #fff;
  opacity: 0.55;
  filter: blur(1px);
  transition: left 0.16s linear;
}

.meter-meta {
  display: flex;
  justify-content: space-between;
  margin-top: 12px;
  font-size: 11px;
  letter-spacing: 0.18em;
  color: var(--faint);
}

.pct {
  font-variant-numeric: tabular-nums;
  color: var(--gold);
}

.tips {
  margin-top: 18px;
  min-height: 20px;
  font-size: 12.5px;
  line-height: 1.7;
  color: rgba(247, 241, 232, 0.62);
}

.tips span::before {
  content: "「";
  color: var(--gold-dim);
}

.tips span::after {
  content: "」";
  color: var(--gold-dim);
}

.foot {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 18px;
  padding-top: 14px;
  border-top: 1px solid rgba(247, 241, 232, 0.08);
  font-size: 10.5px;
  letter-spacing: 0.22em;
  color: rgba(247, 241, 232, 0.4);
}

.dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: #9ce8c0;
  box-shadow: 0 0 10px #9ce8c0;
}

.flash {
  position: absolute;
  inset: 0;
  background: radial-gradient(circle at 50% 70%, #ffeaf2, #ffd0e2 45%, #f7f1e8 100%);
  opacity: 0;
  pointer-events: none;
}
</style>
