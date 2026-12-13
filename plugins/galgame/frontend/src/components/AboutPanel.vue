<template>
  <div class="overlay" @click.self="$emit('close')">
    <div class="panel about">
      <header>
        <div>
          <h2>关于这部绘卷</h2>
          <p class="hint">缘结绘卷 · VISUAL NOVEL ENGINE</p>
        </div>
        <button class="btn ghost small" @click="$emit('close')">关闭</button>
      </header>

      <div class="body scroll">
        <p>
          这是一个住在 Agent 里的日系视觉小说引擎：剧本是纯 JSON，界面是
          Vue 3 + TypeScript + Vite 构建的单页应用，由插件自己的 FastAPI 服务提供。
        </p>
        <ul>
          <li>背景与立绘交给 <b>image_gen</b>，按场景与表情首次生成后永久缓存。</li>
          <li>自由对话走主模型，回复会附带情绪标签，驱动立绘与语音。</li>
          <li>UI 音效默认使用《蔚蓝档案》音效包（本地个人使用，版权归 NEXON Games / Yostar）。</li>
          <li>没有音效包时自动回落到程序合成的提示音，游戏照常可玩。</li>
        </ul>
        <p class="quote">「主人，你回来啦。」</p>
        <p class="small">设计参考了开源项目 LingChat 的交互思路，代码与界面均为独立实现。</p>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
defineEmits<{ close: [] }>();
</script>

<style scoped>
.about {
  width: min(600px, 92vw);
  max-height: 80vh;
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
  letter-spacing: 0.2em;
}

.body {
  margin-top: 16px;
  padding-right: 8px;
  font-size: 13px;
  line-height: 1.9;
  color: rgba(247, 241, 232, 0.78);
}

p {
  margin: 0 0 12px;
}

ul {
  margin: 0 0 14px;
  padding-left: 18px;
}

li {
  margin-bottom: 6px;
}

b {
  color: var(--gold);
  font-weight: 500;
}

.quote {
  margin: 18px 0 10px;
  font-family: var(--serif);
  font-size: 18px;
  letter-spacing: 0.14em;
  color: var(--sakura);
  text-align: center;
}

.small {
  font-size: 11px;
  color: rgba(247, 241, 232, 0.35);
}
</style>
