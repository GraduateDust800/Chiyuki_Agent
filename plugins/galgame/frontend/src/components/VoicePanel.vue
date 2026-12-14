<template>
  <div class="voice-panel">
    <section>
      <h3>角色语音</h3>

      <div class="row">
        <label>语音服务</label>
        <span class="value">
          {{ status.available ? (status.provider === "stepfun" ? `StepFun · ${status.model}` : "tts 插件") : "不可用" }}
        </span>
        <span class="state" :class="{ ok: status.available }">{{ status.available ? "就绪" : status.error || "未配置" }}</span>
      </div>

      <div class="row">
        <label>界面语言</label>
        <select class="select" :value="uiLanguage" @change="onLanguage('ui_language', $event)">
          <option value="zh">简体中文</option>
          <option value="ja">日本語</option>
        </select>
        <span class="state">剧情与选项的显示语言</span>
      </div>

      <div class="row">
        <label>配音语言</label>
        <select class="select" :value="ttsLanguage" @change="onLanguage('tts_language', $event)">
          <option value="zh">中文配音</option>
          <option value="ja">日语配音</option>
        </select>
        <span class="state">台词不同会自动翻译，不改写原意</span>
      </div>

      <div class="row">
        <label>自动朗读</label>
        <button class="btn ghost small" :disabled="!status.available" @click="emit('change', { tts_auto: !auto })">
          {{ auto ? "开启" : "关闭" }}
        </button>
        <span class="state">{{ auto ? "台词出现时自动播放" : "只在点击喇叭时播放" }}</span>
      </div>

      <div class="row">
        <label>语音音量</label>
        <input type="range" min="0" max="1" step="0.01" :value="volume" @input="onVolume" />
        <span class="state">{{ Math.round(volume * 100) }}%</span>
      </div>

      <div class="row">
        <label>当前音色</label>
        <select class="select" :value="voice" @change="onVoice">
          <option v-if="!voice" value="">跟随剧本</option>
          <optgroup v-if="cloned.length" label="复刻音色">
            <option v-for="item in cloned" :key="item.id" :value="item.id">{{ item.name }}</option>
          </optgroup>
          <optgroup label="官方音色">
            <option v-for="item in filtered" :key="item.id" :value="item.id">{{ item.name }}</option>
          </optgroup>
        </select>
        <button class="btn ghost small" :disabled="!status.available || busy" @click="tryVoice(voice)">
          试听
        </button>
      </div>

      <div class="row compact">
        <label>搜索音色</label>
        <input v-model="query" class="text-input" placeholder="按名字 / 描述筛选官方音色" />
        <button class="btn ghost small" :disabled="loading" @click="loadVoices(true)">
          {{ loading ? "读取中…" : "刷新列表" }}
        </button>
      </div>

      <p v-if="message" class="msg" :class="{ bad: messageBad }">{{ message }}</p>
      <p class="note">
        官方音色来自 StepFun 的 /audio/system_voices；复刻音色来自 /audio/voices。
        剧本可以在自己的 character.voice 里指定音色，这里的选择会覆盖它。
      </p>
    </section>

    <section v-if="status.clone_supported">
      <h3>线上音色克隆</h3>
      <p class="note">
        录一段 5~18 秒、安静环境下的说话声（或上传 mp3/wav）。上传后先试听，
        满意再保存为音色。参考音频和克隆结果都只留在你的账号与本地缓存里。
      </p>

      <div class="row compact">
        <label>音色名称</label>
        <input v-model="cloneName" class="text-input" placeholder="例如：千雪 · 本音" />
        <span class="state"></span>
      </div>
      <div class="row compact">
        <label>参考文本</label>
        <input v-model="refText" class="text-input" placeholder="（可选）这段录音说的话，填了复刻更准" />
        <span class="state"></span>
      </div>
      <div class="row compact">
        <label>试听文本</label>
        <input v-model="sampleText" class="text-input" maxlength="50" />
        <span class="state">{{ sampleText.length }}/50</span>
      </div>

      <div class="record-row">
        <button class="btn ghost small record" :class="{ live: recording }" @click="toggleRecord">
          {{ recording ? `停止录音 · ${recordSeconds}s` : "开始录音" }}
        </button>
        <label class="btn ghost small file">
          上传音频
          <input type="file" accept="audio/*" @change="onFile" />
        </label>
        <span class="state">
          {{ audioSeconds ? `参考音频约 ${audioSeconds.toFixed(1)} 秒` : "还没有参考音频" }}
        </span>
      </div>

      <div class="row">
        <label></label>
        <button class="btn ghost small" :disabled="!hasAudio || busy" @click="previewClone">
          {{ busy ? "处理中…" : "试听克隆效果" }}
        </button>
        <button class="btn primary small" :disabled="!hasAudio || busy || !cloneName.trim()" @click="saveClone">
          保存音色
        </button>
      </div>

      <p class="note">
        克隆模型：{{ status.provider === "stepfun" ? cloneModel : "不可用" }} ·
        记录到 data/plugin_data/galgame/voices.json，换电脑后可以重新拉取。
      </p>
    </section>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { api } from "@/api";
import { audio } from "@/composables/useAudio";
import type { TTSStatus, Voice } from "@/types";

const props = defineProps<{
  status: TTSStatus;
  voice: string;
  auto: boolean;
  volume: number;
  characterVoice?: string;
  cloneModel?: string;
  uiLanguage: "zh" | "ja";
  ttsLanguage: "zh" | "ja";
}>();

const emit = defineEmits<{ change: [patch: Record<string, unknown>] }>();

const voices = ref<Voice[]>([]);
const loading = ref(false);
const query = ref("");
const message = ref("");
const messageBad = ref(false);
const busy = ref(false);

const cloneName = ref("");
const refText = ref("");
const sampleText = ref(props.ttsLanguage === "ja" ? "今日もおつかれさま。少し休んでいきませんか？" : "今天也辛苦了，要不要一起坐下歇一会儿？");
watch(() => props.ttsLanguage, (lang) => {
  sampleText.value = lang === "ja" ? "今日もおつかれさま。少し休んでいきませんか？" : "今天也辛苦了，要不要一起坐下歇一会儿？";
});
const audioData = ref("");
const audioSeconds = ref(0);
const recording = ref(false);
const recordSeconds = ref(0);

let recorder: MediaRecorder | null = null;
let chunks: BlobPart[] = [];
let stream: MediaStream | null = null;
let recordTimer = 0;
let autoStopTimer = 0;

const cloneModel = computed(() => props.cloneModel || "step-tts-2");
const cloned = computed(() => voices.value.filter((item) => item.source === "cloned"));
const hasAudio = computed(() => Boolean(audioData.value));

const filtered = computed(() => {
  const q = query.value.trim().toLowerCase();
  const list = voices.value.filter((item) => item.source !== "cloned");
  if (!q) return list;
  return list.filter((item) =>
    `${item.name} ${item.id} ${item.description || ""} ${item.scene || ""}`.toLowerCase().includes(q)
  );
});

function flash(text: string, bad = false) {
  message.value = text;
  messageBad.value = bad;
}

function onLanguage(key: "ui_language" | "tts_language", event: Event) {
  emit("change", { [key]: (event.target as HTMLSelectElement).value });
}

function onVolume(event: Event) {
  emit("change", { tts_volume: Number((event.target as HTMLInputElement).value) });
}

function onVoice(event: Event) {
  emit("change", { tts_voice: (event.target as HTMLSelectElement).value });
}

async function loadVoices(refresh = false) {
  if (!props.status.available) return;
  loading.value = true;
  try {
    const res = await api.ttsVoices(refresh);
    voices.value = res.voices || [];
    if (!voices.value.length && res.error) flash(res.error, true);
  } catch (err) {
    flash(`音色列表读取失败：${(err as Error).message}`, true);
  } finally {
    loading.value = false;
  }
}

async function tryVoice(voiceId: string) {
  if (!props.status.available || busy.value) return;
  busy.value = true;
  try {
    const res = await api.ttsPreview({ sample_text: sampleText.value || "今天天气不错", voice: voiceId });
    if (!res.ok || !res.url) throw new Error(res.error || "试听失败");
    await audio.playVoice(res.url, props.volume);
    flash("正在试听");
  } catch (err) {
    flash(`试听失败：${(err as Error).message}`, true);
  } finally {
    busy.value = false;
  }
}

function blobToDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(reader.error || new Error("读取音频失败"));
    reader.readAsDataURL(blob);
  });
}

function measureDuration(blob: Blob): Promise<number> {
  return new Promise((resolve) => {
    const url = URL.createObjectURL(blob);
    const el = new Audio();
    const done = (value: number) => {
      URL.revokeObjectURL(url);
      resolve(Number.isFinite(value) ? value : 0);
    };
    el.onloadedmetadata = () => done(el.duration);
    el.onerror = () => done(0);
    el.src = url;
  });
}

async function setAudio(blob: Blob, label: string) {
  if (blob.size > 9 * 1024 * 1024) {
    flash("音频太大了（建议 18 秒以内）", true);
    return;
  }
  const [dataUrl, seconds] = await Promise.all([blobToDataUrl(blob), measureDuration(blob)]);
  audioData.value = dataUrl;
  audioSeconds.value = seconds;
  const hint = seconds && seconds < 4 ? "（有点短，建议 5~18 秒）" : "";
  flash(`${label}已载入：${seconds ? seconds.toFixed(1) + " 秒" : (blob.size / 1024).toFixed(0) + " KB"}${hint}`);
}

function onFile(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (file) void setAudio(file, "上传的音频");
  input.value = "";
}

async function toggleRecord() {
  if (recording.value) {
    stopRecord();
    return;
  }
  if (!navigator.mediaDevices?.getUserMedia) {
    flash("这个浏览器不支持录音，请改用上传音频", true);
    return;
  }
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    chunks = [];
    recorder = new MediaRecorder(stream);
    recorder.ondataavailable = (event) => {
      if (event.data && event.data.size) chunks.push(event.data);
    };
    recorder.onstop = async () => {
      const blob = new Blob(chunks, { type: recorder?.mimeType || "audio/webm" });
      stream?.getTracks().forEach((track) => track.stop());
      stream = null;
      recorder = null;
      if (blob.size > 1000) await setAudio(blob, "录音");
      else flash("没有录到声音，再试一次？", true);
    };
    recorder.start();
    recording.value = true;
    recordSeconds.value = 0;
    recordTimer = window.setInterval(() => {
      recordSeconds.value += 1;
    }, 1000);
    autoStopTimer = window.setTimeout(stopRecord, 17000);
    flash("正在录音，读一段自然的话吧");
  } catch (err) {
    flash(`无法打开麦克风：${(err as Error).message}`, true);
  }
}

function stopRecord() {
  window.clearInterval(recordTimer);
  window.clearTimeout(autoStopTimer);
  recording.value = false;
  if (recorder && recorder.state !== "inactive") recorder.stop();
}

async function previewClone() {
  if (!hasAudio.value || busy.value) return;
  busy.value = true;
  try {
    const res = await api.ttsPreview({
      sample_text: sampleText.value || "今天天气不错",
      audio: audioData.value,
      text: refText.value.trim(),
    });
    if (!res.ok || !res.url) throw new Error(res.error || "试听失败");
    await audio.playVoice(res.url, props.volume);
    flash("这是克隆出来的声音，听听像不像？");
  } catch (err) {
    flash(`克隆试听失败：${(err as Error).message}`, true);
  } finally {
    busy.value = false;
  }
}

async function saveClone() {
  if (!hasAudio.value || busy.value || !cloneName.value.trim()) return;
  busy.value = true;
  try {
    const res = await api.ttsClone({
      name: cloneName.value.trim(),
      audio: audioData.value,
      text: refText.value.trim(),
    });
    if (!res.ok || !res.voice) throw new Error(res.error || "克隆失败");
    voices.value = [
      { id: res.voice.id, name: res.voice.name, source: "cloned" },
      ...voices.value.filter((item) => item.id !== res.voice!.id),
    ];
    emit("change", { tts_voice: res.voice.id });
    flash(res.duplicated ? "这个音色之前已经创建过，已直接选用" : `音色「${res.voice.name}」已保存`);
    audioData.value = "";
    audioSeconds.value = 0;
  } catch (err) {
    flash(`克隆失败：${(err as Error).message}`, true);
  } finally {
    busy.value = false;
  }
}

watch(
  () => props.status.available,
  (ready) => {
    if (ready) void loadVoices();
  },
  { immediate: true }
);

onBeforeUnmount(() => {
  window.clearInterval(recordTimer);
  window.clearTimeout(autoStopTimer);
  if (recorder && recorder.state !== "inactive") recorder.stop();
  stream?.getTracks().forEach((track) => track.stop());
});
</script>

<style scoped>
section {
  padding: 16px 0;
  border-bottom: 1px solid rgba(255, 255, 255, 0.06);
}

section:last-child {
  border-bottom: none;
}

h3 {
  margin: 0 0 12px;
  font-size: 10.5px;
  letter-spacing: 0.26em;
  color: rgba(255, 183, 209, 0.8);
  font-weight: 500;
}

.row {
  display: grid;
  grid-template-columns: 120px 1fr auto;
  align-items: center;
  gap: 14px;
  min-height: 38px;
  font-size: 12.5px;
  color: rgba(247, 241, 232, 0.82);
}

.row.compact {
  margin-top: 6px;
}

.row label {
  color: rgba(247, 241, 232, 0.6);
  letter-spacing: 0.08em;
}

.row .btn {
  justify-self: start;
}

.value {
  font-size: 12px;
  color: var(--gold);
}

.state {
  font-size: 10.5px;
  color: rgba(247, 241, 232, 0.4);
  text-align: right;
}

.state.ok {
  color: rgba(160, 235, 190, 0.75);
}

.select,
.text-input {
  min-width: 0;
  padding: 8px 12px;
  border-radius: 9px;
  border: 1px solid rgba(247, 241, 232, 0.14);
  background: rgba(4, 7, 14, 0.6);
  color: var(--cream);
  font-size: 12.5px;
  outline: none;
}

.select:focus,
.text-input:focus {
  border-color: rgba(255, 183, 209, 0.5);
}

.record-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin: 10px 0 4px;
}

.record.live {
  color: #2a1020;
  background: linear-gradient(120deg, rgba(255, 123, 168, 0.92), rgba(255, 183, 209, 0.8));
  border-color: transparent;
}

.file {
  position: relative;
  overflow: hidden;
}

.file input {
  position: absolute;
  inset: 0;
  opacity: 0;
  cursor: pointer;
}

.msg {
  margin: 10px 0 0;
  font-size: 11px;
  color: rgba(255, 183, 209, 0.8);
}

.msg.bad {
  color: rgba(255, 150, 130, 0.9);
}

.note {
  margin: 10px 0 0;
  font-size: 10.5px;
  line-height: 1.7;
  color: rgba(247, 241, 232, 0.38);
}

input[type="range"] {
  appearance: none;
  -webkit-appearance: none;
  height: 3px;
  border-radius: 99px;
  background: rgba(247, 241, 232, 0.16);
  outline: none;
}

input[type="range"]::-webkit-slider-thumb {
  appearance: none;
  -webkit-appearance: none;
  width: 13px;
  height: 13px;
  border-radius: 50%;
  background: var(--sakura);
  box-shadow: 0 0 12px rgba(255, 183, 209, 0.6);
  cursor: pointer;
}

@media (max-width: 600px) {
  .row {
    grid-template-columns: 84px 1fr auto;
    gap: 8px;
  }
}
</style>
