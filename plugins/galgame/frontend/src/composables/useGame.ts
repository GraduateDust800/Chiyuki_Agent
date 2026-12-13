import { reactive, ref } from "vue";
import { api } from "@/api";
import type {
  Bootstrap,
  BranchBeat,
  Character,
  DrawState,
  HistoryEntry,
  SaveState,
  SaveSummary,
  Story,
  StoryMeta,
  StoryNode,
  StoryOption,
  SuggestedAction,
} from "@/types";
import { audio } from "./useAudio";

export interface Toast {
  id: number;
  text: string;
  tone: "info" | "warn" | "good";
}

const GRADIENTS = [
  "linear-gradient(160deg,#1b2140 0%, #34224a 45%, #6b3550 100%)",
  "linear-gradient(160deg,#101a2e 0%, #1f3550 50%, #4d5a7a 100%)",
  "linear-gradient(160deg,#221a30 0%, #452a3c 50%, #8a4a52 100%)",
  "linear-gradient(160deg,#0f1c24 0%, #1d3a44 50%, #3c6a6a 100%)",
  "linear-gradient(160deg,#241a26 0%, #4a2c3a 50%, #a05a63 100%)",
];

export function gradientFor(key: string): string {
  let hash = 0;
  for (let i = 0; i < key.length; i += 1) hash = (hash * 31 + key.charCodeAt(i)) | 0;
  return GRADIENTS[Math.abs(hash) % GRADIENTS.length];
}

export function createGame(boot: Bootstrap) {
  const story = ref<Story | null>(null);
  const toastId = ref(0);

  const state = reactive({
    ready: false,
    nodeId: "",
    node: null as StoryNode | null,
    history: [] as HistoryEntry[],
    affection: 0,
    line: 0,
    choices: [] as StoryOption[],
    ending: false,
    bgKey: "",
    bgUrl: "",
    bgPrompt: "",
    bgLoading: false,
    sprites: {} as Record<string, string>,
    spriteUrl: "",
    spriteLoading: false,
    spriteEmotion: "normal",
    freeBusy: false,
    freeTurns: 0,
    freeReply: "",
    freeEmotion: "normal",
    toasts: [] as Toast[],
    drawAvailable: boot.autodraw.available,
    drawModel: boot.autodraw.model || "",
    titleBg: "",
    galleryOpen: false,
    elapsed: 0,
    // --- improvised story / voice ---
    branching: false,
    branchEnabled: Boolean(boot.branch?.enabled),
    suggestEnabled:
      Boolean(boot.branch?.enabled) && boot.branch?.suggest?.enabled !== false,
    suggestions: [] as SuggestedAction[],
    suggestBusy: false,
    /** The player's own line, shown as a beat before the heroine answers. */
    playerLine: null as { text: string; speaker: string } | null,
    ttsAvailable: Boolean(boot.tts?.available),
    ttsOn: boot.settings?.tts_auto ?? true,
    ttsVolume: boot.settings?.tts_volume ?? 0.9,
    voice: boot.settings?.tts_voice || boot.character.voice || "",
    ttsBusy: false,
    voiceUrl: "",
  });

  let storyId = boot.story.id;
  let autoSaveTimer: number | null = null;
  let startedAt = Date.now();
  let bgToken = 0;
  let spriteToken = 0;
  let speechToken = 0;
  /** Runs when the player clicks past their own line. */
  let pendingBeat: (() => void) | null = null;
  /** Options of the node before the player picked, restored when a branch fails. */
  let previousChoices: StoryOption[] = [];

  const nodes = () => story.value?.nodes ?? {};

  function notify(text: string, tone: Toast["tone"] = "info") {
    const id = (toastId.value += 1);
    state.toasts.push({ id, text, tone });
    window.setTimeout(() => {
      state.toasts = state.toasts.filter((item) => item.id !== id);
    }, 4200);
  }

  function publicHistory(limit = 30): HistoryEntry[] {
    return state.history.slice(-limit);
  }

  // ---------------------------------------------------------------- story IO
  async function loadStory(id = storyId): Promise<boolean> {
    try {
      const res = await api.story(id);
      story.value = res.story;
      storyId = res.story.id;
      if (res.meta) boot.story = res.meta as StoryMeta;
      if (res.character) boot.character = res.character as Character;
      if (!state.voice) state.voice = res.character?.voice || "";
      return true;
    } catch (err) {
      notify(`剧本载入失败：${(err as Error).message}`, "warn");
      return false;
    }
  }

  async function init() {
    const savedStory = String(boot.settings.story || "").trim();
    let ok = await loadStory(savedStory || undefined);
    if (!ok && savedStory) ok = await loadStory();
    if (!ok) return;
    await warmTitleBackground();
    state.ready = true;
  }

  async function warmTitleBackground() {
    const start = story.value?.start;
    const first = start ? nodes()[start] : null;
    const prompt =
      first?.bg_prompt ||
      "日式宅邸的缘侧走廊，黄昏，樱花，暖橘色夕光，日系视觉小说背景，无人物";
    const url = await ensureBackground(prompt, "title");
    if (url) state.titleBg = url;
  }

  /** Switch to another story from the title screen. */
  async function switchStory(id: string): Promise<boolean> {
    if (id === storyId) return true;
    const ok = await loadStory(id);
    if (!ok) return false;
    state.history = [];
    state.affection = 0;
    state.line = 0;
    state.node = null;
    state.nodeId = "";
    state.choices = [];
    state.suggestions = [];
    state.ending = false;
    state.bgKey = "";
    state.bgUrl = "";
    state.bgPrompt = "";
    state.titleBg = "";
    state.sprites = {};
    state.spriteUrl = "";
    clearPlayerLine();
    state.voice = boot.character.voice || "";
    audio.stopVoice();
    void api.settings({ story: id }).catch(() => undefined);
    void warmTitleBackground();
    return true;
  }

  // ------------------------------------------------------------------ scenes
  async function ensureBackground(prompt: string, key: string): Promise<string> {
    if (!prompt) return "";
    if (!state.drawAvailable) {
      // Still remember the description: AI continuations borrow it so the
      // story knows which place it is in, even with drawing switched off.
      state.bgPrompt = prompt;
      return "";
    }
    if (state.bgKey === key && state.bgUrl) {
      state.bgPrompt = prompt;
      return state.bgUrl;
    }
    const token = (bgToken += 1);
    state.bgLoading = true;
    const previousKey = state.bgKey;
    const previousUrl = state.bgUrl;
    const previousPrompt = state.bgPrompt;
    state.bgKey = key;
    state.bgPrompt = prompt;
    try {
      const first = await api.draw({ kind: "bg", prompt, scene: key, story_id: storyId });
      const url = await resolveDraw(first, "bg");
      if (token !== bgToken) return "";
      if (url) {
        state.bgUrl = url;
        return url;
      }
      state.bgKey = previousKey;
      state.bgUrl = previousUrl;
      state.bgPrompt = previousPrompt;
      return "";
    } catch (err) {
      if (token === bgToken) {
        state.bgKey = previousKey;
        state.bgUrl = previousUrl;
        state.bgPrompt = previousPrompt;
        notify(`背景生成失败：${(err as Error).message}`, "warn");
      }
      return "";
    } finally {
      if (token === bgToken) state.bgLoading = false;
    }
  }

  async function ensureSprite(emotion: string): Promise<string> {
    const label = emotion || "normal";
    state.spriteEmotion = label;
    if (!state.drawAvailable) return "";
    const cached = state.sprites[label];
    if (cached) {
      state.spriteUrl = cached;
      return cached;
    }
    const token = (spriteToken += 1);
    state.spriteLoading = true;
    try {
      const first = await api.draw({ kind: "sprite", emotion: label, story_id: storyId });
      const url = await resolveDraw(first, "sprite");
      if (token !== spriteToken) return "";
      if (url) {
        state.sprites[label] = url;
        state.spriteUrl = url;
        return url;
      }
      return "";
    } catch (err) {
      notify(`立绘生成失败：${(err as Error).message}`, "warn");
      return "";
    } finally {
      if (token === spriteToken) state.spriteLoading = false;
    }
  }

  async function resolveDraw(first: DrawState, kind: "bg" | "sprite"): Promise<string> {
    if (first.state === "done" && first.url) return first.url;
    if (first.state === "running" && first.key) {
      return await pollDraw(first.key);
    }
    if (first.state === "failed") {
      notify(`绘图失败：${first.reason || "未知原因"}`, "warn");
    }
    return "";
  }

  async function pollDraw(key: string, timeoutMs = 200000): Promise<string> {
    const deadline = Date.now() + timeoutMs;
    let delay = 900;
    while (Date.now() < deadline) {
      await new Promise((resolve) => window.setTimeout(resolve, delay));
      delay = Math.min(3200, delay + 250);
      try {
        const res = await api.drawJob(key);
        if (res.job.state === "done" && res.job.url) return res.job.url;
        if (res.job.state === "failed") return "";
      } catch {
        return "";
      }
    }
    return "";
  }

  // ------------------------------------------------------------------- voice
  function currentVoice(): string {
    return state.voice || boot.character.voice || "";
  }

  function setVoice(voiceId: string) {
    state.voice = voiceId;
    void api.ttsVoice(voiceId).catch(() => undefined);
  }

  function setTts(enabled: boolean) {
    state.ttsOn = enabled;
    if (!enabled) stopVoice();
  }

  function stopVoice() {
    speechToken += 1;
    audio.stopVoice();
    state.voiceUrl = "";
  }

  /** Read the current line out loud (StepFun / tts plugin through the backend). */
  async function speakCurrent(force = false) {
    const node = state.node;
    if (!node || node.type === "choice" || node.type === "end") return;
    if (!force && !state.ttsOn) return;
    if (!state.ttsAvailable || !node.text) return;
    const speaker = String(node.speaker || "").trim();
    const selfNames = [boot.character.display_name, boot.character.name].filter(Boolean);
    if (!force && speaker && !selfNames.includes(speaker)) return; // narration stays silent
    const token = (speechToken += 1);
    state.ttsBusy = true;
    try {
      const res = await api.ttsSpeak({
        text: node.text,
        emotion: node.emotion || "normal",
        voice: currentVoice(),
        story_id: storyId,
      });
      if (token !== speechToken) return;
      if (res.ok && res.url) {
        state.voiceUrl = res.url;
        await audio.playVoice(res.url, state.ttsVolume);
      } else if (force) {
        notify(`语音：${res.error || "生成失败"}`, "warn");
      }
    } catch (err) {
      if (force) notify(`语音：${(err as Error).message}`, "warn");
    } finally {
      if (token === speechToken) state.ttsBusy = false;
    }
  }

  function setVolume(value: number) {
    state.ttsVolume = Math.max(0, Math.min(1, value));
    audio.setVoiceVolume(state.ttsVolume);
  }

  // ------------------------------------------------------------------- flow
  function applyNode(node: StoryNode, options: { record?: boolean } = {}) {
    state.node = node;
    state.nodeId = node.id;
    state.choices = node.type === "choice" ? node.options ?? [] : [];
    state.ending = node.type === "end";
    state.freeTurns = 0;
    // Ideas belong to the node that produced them.
    state.suggestions = [];
    if (options.record !== false && node.text) {
      state.history.push({
        role: "assistant",
        text: node.text,
        emotion: node.emotion,
        speaker: node.speaker || boot.character.display_name,
        at: Date.now(),
      });
    }
    if (node.sfx) audio.playCue(node.sfx);
    if (node.emotion) {
      void ensureSprite(node.emotion);
      audio.playEmotion(node.emotion, { volume: 0.6 });
    }
    if (node.bg_prompt) {
      void ensureBackground(node.bg_prompt, node.bg || node.id);
    }
    stopVoice();
    if (node.type === "line") void speakCurrent();
    scheduleAutoSave();
  }

  function goTo(nodeId: string) {
    if (!nodeId) {
      notify("剧本到这里就断了喵…", "warn");
      return;
    }
    const node = nodes()[nodeId];
    if (!node) {
      notify(`找不到节点 ${nodeId}`, "warn");
      return;
    }
    state.line += 1;
    state.history.length = Math.min(state.history.length, 200);
    applyNode(node);
  }

  function startNew() {
    const start = story.value?.start;
    if (!start) {
      notify("剧本没有起点喵", "warn");
      return;
    }
    stopVoice();
    state.history = [];
    state.affection = 0;
    state.line = 0;
    state.bgKey = "";
    state.bgUrl = "";
    state.bgPrompt = "";
    state.sprites = {};
    state.spriteUrl = "";
    clearPlayerLine();
    startedAt = Date.now();
    goTo(start);
  }

  function advance() {
    // The player's own line is its own beat: click once to move on.
    if (state.playerLine) {
      state.playerLine = null;
      const next = pendingBeat;
      pendingBeat = null;
      if (next) next();
      return;
    }
    const node = state.node;
    if (!node) return;
    if (node.type === "choice") return;
    if (node.type === "free") return;
    if (node.type === "end") {
      if (node.next) goTo(node.next);
      return;
    }
    if (node.next) goTo(node.next);
  }

  /**
   * Echo what the player just chose/typed as a line of their own, then run
   * ``after`` on the next click — so a choice reads "you said X" → "she
   * answered Y" instead of jumping straight to her reply.
   */
  function showPlayerLine(text: string, after?: () => void) {
    const value = String(text || "").trim();
    if (!value) {
      after?.();
      return;
    }
    state.playerLine = { text: value, speaker: "你" };
    pendingBeat = after ?? null;
  }

  function clearPlayerLine() {
    state.playerLine = null;
    pendingBeat = null;
  }

  function applyAffection(delta: number) {
    state.affection = Math.max(
      0,
      Math.min(story.value?.affection_max ?? 20, state.affection + (delta || 0))
    );
  }

  function pick(option: StoryOption, index: number) {
    applyAffection(option.affection || 0);
    audio.playCue("select");
    state.history.push({ role: "user", text: option.text, at: Date.now() });
    void index;
    previousChoices = state.choices.slice();
    state.choices = [];
    notify(`好感度 ${option.affection >= 0 ? "+" : ""}${option.affection}`, "good");
    if (option.dynamic || !option.next) {
      // Start writing the next beat while the player reads their own line.
      showPlayerLine(option.text);
      void runBranch(option.text, { defer: true });
      return;
    }
    showPlayerLine(option.text, () => goTo(option.next));
  }

  /** The player typed their own action at a choice node instead of picking. */
  function submitCustom(text: string) {
    const value = String(text || "").trim();
    if (!value || state.branching) return;
    if (!state.branchEnabled) {
      notify("这个剧本暂时没有开启 AI 续写", "warn");
      return;
    }
    previousChoices = state.choices.slice();
    state.choices = [];
    state.history.push({ role: "user", text: value, at: Date.now() });
    audio.playCue("confirm");
    showPlayerLine(value);
    void runBranch(value, { defer: true });
  }

  /** Ask the model for the next beat and splice it into the local story graph. */
  async function runBranch(action: string, options: { defer?: boolean } = {}) {
    if (state.branching) return;
    state.branching = true;
    stopVoice();
    try {
      const res = await api.branch({
        story_id: storyId,
        node_id: state.nodeId,
        text: action,
        history: publicHistory(18),
        affection: state.affection,
        bg: state.bgKey,
        bg_prompt: state.bgPrompt,
      });
      const beat = res as unknown as BranchBeat;
      if (!beat.nodes || !beat.start) throw new Error("模型没有生成可用剧情");
      const target = story.value;
      if (target) target.nodes = { ...target.nodes, ...beat.nodes };
      const start = beat.start;
      const apply = () => {
        if (beat.offline) notify("模型暂时没接上，先给你一个过渡选项", "warn");
        else if (beat.scene?.changed) notify("场景换了，正在画新的背景…", "info");
        goTo(start);
      };
      // Deferred: the beat was written while the player's line was on screen.
      if (options.defer && state.playerLine) pendingBeat = apply;
      else apply();
    } catch (err) {
      if (previousChoices.length) state.choices = previousChoices.slice();
      notify(`AI 续写失败：${(err as Error).message}`, "warn");
      audio.playCue("error");
    } finally {
      state.branching = false;
    }
  }

  /**
   * "Give me a few ideas": ask the model what the player could do here.
   * The result is player-side actions, so one click can be sent as a branch.
   */
  async function suggestActions() {
    if (state.suggestBusy || !state.suggestEnabled) return;
    const node = state.node;
    if (!node || node.type === "end") return;
    if (!state.branchEnabled) {
      notify("这个剧本暂时没有开启 AI 续写", "warn");
      return;
    }
    state.suggestBusy = true;
    audio.playCue("click");
    try {
      const avoid = [
        ...state.suggestions.map((item) => item.text),
        ...(node.options || []).map((option) => option.text),
      ].filter(Boolean);
      const res = await api.suggest({
        story_id: storyId,
        node_id: node.id,
        history: publicHistory(12),
        affection: state.affection,
        avoid,
        bg_prompt: state.bgPrompt,
      });
      const options = (res.options || [])
        .filter((item) => String(item.text || "").trim())
        .slice(0, 4);
      state.suggestions = options;
      if (!options.length) notify("这次没想出什么好主意，再点一次试试", "warn");
      else if (res.offline) notify("模型暂时没接上，先给你几个通用的主意", "warn");
      else audio.playCue("confirm", { volume: 0.5 });
    } catch (err) {
      notify(`想主意失败：${(err as Error).message}`, "warn");
    } finally {
      state.suggestBusy = false;
    }
  }

  async function submitFree(text: string) {
    const node = state.node;
    const value = text.trim();
    if (!node || !value || state.freeBusy) return;
    state.freeBusy = true;
    state.history.push({ role: "user", text: value, at: Date.now() });
    audio.playCue("click");
    try {
      const res = await api.free({
        story_id: storyId,
        node_id: node.id,
        text: value,
        history: publicHistory(26),
      });
      state.freeTurns += 1;
      const reply = String(res.text || "").trim() || "……";
      state.history.push({
        role: "assistant",
        text: reply,
        emotion: res.emotion,
        speaker: boot.character.display_name,
        at: Date.now(),
      });
      state.freeReply = reply;
      state.freeEmotion = res.emotion || "normal";
      void ensureSprite(res.emotion || "normal");
      if (res.offline) audio.playCue("error");
      else audio.playEmotion(res.emotion || "normal", { volume: 0.55 });
      if (state.ttsOn) {
        void speakText(reply, res.emotion || "normal");
      }
    } catch (err) {
      notify(`对话失败：${(err as Error).message}`, "warn");
      audio.playCue("error");
    } finally {
      state.freeBusy = false;
    }
  }

  /** Speak an arbitrary line (free chat) without changing the current node. */
  async function speakText(text: string, emotion = "normal") {
    if (!text || !state.ttsAvailable) return;
    const token = (speechToken += 1);
    try {
      const res = await api.ttsSpeak({
        text,
        emotion,
        voice: currentVoice(),
        story_id: storyId,
      });
      if (token !== speechToken || !res.ok || !res.url) return;
      state.voiceUrl = res.url;
      await audio.playVoice(res.url, state.ttsVolume);
    } catch {
      /* voice is best-effort */
    }
  }

  function leaveFree() {
    const node = state.node;
    if (!node) return;
    if (node.next) goTo(node.next);
  }

  // ------------------------------------------------------------------- save
  function snapshot(): SaveState {
    return {
      story_id: storyId,
      node_id: state.nodeId,
      line: state.line,
      affection: state.affection,
      history: state.history.slice(-80),
      scene: {
        bg: state.bgKey,
        bgUrl: state.bgUrl,
        bgPrompt: state.bgPrompt,
        sprite: { ...state.sprites },
      },
      elapsed: Math.round((Date.now() - startedAt) / 1000),
    };
  }

  function scheduleAutoSave() {
    if (autoSaveTimer) window.clearTimeout(autoSaveTimer);
    autoSaveTimer = window.setTimeout(() => {
      if (!state.nodeId) return;
      void api.save("auto", snapshot(), storyId).catch(() => undefined);
    }, 900);
  }

  async function saveSlot(slot: string): Promise<SaveSummary[] | null> {
    try {
      const res = await api.save(slot, snapshot(), storyId);
      notify(slot === "auto" ? "已自动存档" : `已保存到存档 ${slot}`, "good");
      return res.saves;
    } catch (err) {
      notify(`存档失败：${(err as Error).message}`, "warn");
      return null;
    }
  }

  async function applySave(data: any) {
    if (!data) return;
    if (data.story_id && data.story_id !== storyId) {
      const ok = await loadStory(data.story_id);
      if (!ok) return;
    }
    clearPlayerLine();
    state.affection = Number(data.affection) || 0;
    state.line = Number(data.line) || 1;
    state.history = Array.isArray(data.history) ? data.history : [];
    state.bgKey = data.scene?.bg || "";
    state.bgUrl = data.scene?.bgUrl || "";
    state.bgPrompt = data.scene?.bgPrompt || "";
    state.sprites = data.scene?.sprite || {};
    state.spriteUrl = "";
    const node = nodes()[data.node_id];
    if (!node) {
      notify("这段存档里的剧情已经找不到了，从本幕开头重新开始", "warn");
      const start = story.value?.start;
      if (start && nodes()[start]) {
        goTo(start);
      }
      return false;
    }
    applyNode(node, { record: false });
    startedAt = Date.now() - (Number(data.elapsed) || 0) * 1000;
    audio.playCue("confirm");
    notify("读档完成", "good");
    return true;
  }

  async function loadSlot(slot: string): Promise<boolean> {
    try {
      const res = await api.load(slot, storyId);
      await applySave(res.save);
      return true;
    } catch (err) {
      notify(`读档失败：${(err as Error).message}`, "warn");
      return false;
    }
  }

  async function deleteSlot(slot: string): Promise<SaveSummary[] | null> {
    try {
      const res = await api.deleteSave(slot, storyId);
      return res.saves;
    } catch (err) {
      notify(`删除失败：${(err as Error).message}`, "warn");
      return null;
    }
  }

  // ------------------------------------------------------------------ misc
  async function saveSettings(patch: Record<string, unknown>) {
    try {
      await api.settings(patch);
    } catch {
      /* settings are best-effort */
    }
  }

  return {
    boot,
    state,
    story,
    init,
    startNew,
    goTo,
    advance,
    pick,
    submitCustom,
    submitFree,
    suggestActions,
    leaveFree,
    switchStory,
    saveSlot,
    loadSlot,
    deleteSlot,
    applySave,
    saveSettings,
    snapshot,
    notify,
    ensureSprite,
    ensureBackground,
    speakCurrent,
    stopVoice,
    setVoice,
    setTts,
    setVolume,
    nodes,
    gradient: gradientFor,
  } as const;
}

export type Game = ReturnType<typeof createGame>;
