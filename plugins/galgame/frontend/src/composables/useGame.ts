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
  SceneMark,
  Story,
  StoryMeta,
  StoryNode,
  StoryOption,
  SuggestedAction,
} from "@/types";
import { audio } from "./useAudio";
import { diffOf } from "@/emotion";

export interface Toast {
  id: number;
  text: string;
  tone: "info" | "warn" | "good";
}

/**
 * The in-memory log is bounded, but generously: a finished run is archived
 * whole (绘卷回廊 · 场景回顾), and the model only ever reads its tail.
 * The oldest entries go, never the line just spoken.
 */
const HISTORY_CAP = 2000;
/** How much of the log a save file carries (a run resumed after a restart keeps this much). */
const SAVED_HISTORY = 200;

const GRADIENTS = [
  "linear-gradient(160deg,#1b2140 0%, #34224a 45%, #6b3550 100%)",
  "linear-gradient(160deg,#101a2e 0%, #1f3550 50%, #4d5a7a 100%)",
  "linear-gradient(160deg,#221a30 0%, #452a3c 50%, #8a4a52 100%)",
  "linear-gradient(160deg,#0f1c24 0%, #1d3a44 50%, #3c6a6a 100%)",
  "linear-gradient(160deg,#241a26 0%, #4a2c3a 50%, #a05a63 100%)",
];

/** AI music mood -> the cue key served by the audio manifest. */
const MUSIC_CUES: Record<string, string> = {
  theme: "bgm",
  rain: "rain",
  festival: "fireworks",
};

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
    /** The picture on screen already contains people (a CG): no bust. */
    stageCg: false,
    /** A standalone CG's picture (empty = the background is the picture). */
    cgUrl: "",
    /** Prompt of the CG on screen, so a lost file can be redrawn. */
    cgPrompt: "",
    cgLoading: false,
    /** Beats since the last fresh CG — the model paces illustrations with it. */
    sinceCg: 0,
    /** Current music mood (theme / rain / festival / silence). */
    music: "theme",
    sprites: {} as Record<string, string>,
    spriteUrl: "",
    spriteLoading: false,
    spriteEmotion: "normal",
    /** Stage slot of the sprite (left / center / right), sticky between lines. */
    spritePosition: "center",
    freeBusy: false,
    freeTurns: 0,
    freeReply: "",
    freeEmotion: "normal",
    toasts: [] as Toast[],
    /** This run reached its ending and was archived into 场景回顾. */
    archived: false,
    drawAvailable: boot.autodraw.available,
    drawModel: boot.autodraw.model || "",
    titleBg: "",
    galleryOpen: false,
    elapsed: 0,
    // --- improvised story / voice ---
    branching: false,
    branchEnabled: Boolean(boot.branch?.enabled),
    /** This script lets the model close the story ("生成结局"). */
    endingEnabled: Boolean(boot.story?.ending?.enabled),
    /** The model may expand a short chosen option into the player's real move. */
    refineEnabled:
      Boolean(boot.branch?.enabled) && boot.branch?.refine?.enabled !== false,
    /** True while the clicked option is being expanded (before the beat). */
    refining: false,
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
    uiLanguage: boot.settings?.ui_language || "zh",
    ttsLanguage: boot.settings?.tts_language || "ja",
    ttsBusy: false,
    voiceUrl: "",
  });

  let storyId = boot.story.id;
  let autoSaveTimer: number | null = null;
  let startedAt = Date.now();
  let bgToken = 0;
  let cgToken = 0;
  let spriteToken = 0;
  let speechToken = 0;
  /** Runs when the player clicks past their own line. */
  let pendingBeat: (() => void) | null = null;
  /** Options of the node before the player picked, restored when a branch fails. */
  let previousChoices: StoryOption[] = [];
  /** Where the picture changed during this run — the spine of an archived replay. */
  let sceneLog: SceneMark[] = [];
  /** Identifies this playthrough in the archive; one run is archived once. */
  let runId = newRunId();
  let runArchived = false;
  let lastEnding: StoryNode | null = null;
  let archiveTimer: number | null = null;

  const nodes = () => story.value?.nodes ?? {};

  function newRunId(): string {
    return `run-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
  }

  /** Forget the previous playthrough: a fresh log, fresh scene marks, fresh id. */
  function beginRun() {
    sceneLog = [];
    runId = newRunId();
    runArchived = false;
    lastEnding = null;
    state.archived = false;
    if (archiveTimer) window.clearTimeout(archiveTimer);
    archiveTimer = null;
  }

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
      const res = await api.story(id, boot.settings?.ui_language || "zh");
      story.value = res.story;
      storyId = res.story.id;
      if (res.meta) {
        boot.story = res.meta as StoryMeta;
        state.endingEnabled = Boolean(res.meta.ending?.enabled);
      }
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
    // Quietly: the title screen shows ``titleBg``, and this draw must never
    // touch ``bgUrl`` — otherwise a slow generation started before "继续" is
    // clicked lands on top of the frame the save just restored.
    const url = await ensureBackground(prompt, "title", { quiet: true });
    if (url) state.titleBg = url;
  }

  /**
   * Is this picture still readable? Generated images are a *cache*: the
   * trimmer, a wiped folder or a fresh machine can take them away, and a
   * dead URL shows up as a black stage instead of falling back.
   */
  function probeImage(url: string, timeoutMs = 4000): Promise<boolean> {
    const target = String(url || "").trim();
    if (!target) return Promise.resolve(false);
    return new Promise((resolve) => {
      let settled = false;
      const done = (ok: boolean) => {
        if (settled) return;
        settled = true;
        resolve(ok);
      };
      try {
        const image = new Image();
        image.onload = () => done(true);
        image.onerror = () => done(false);
        image.src = target;
        window.setTimeout(() => done(false), timeoutMs);
      } catch {
        done(false);
      }
    });
  }

  /** Drop sprite expressions whose file is gone, so they get redrawn. */
  async function liveSprites(sprites: Record<string, string>): Promise<Record<string, string>> {
    const entries = Object.entries(sprites || {}).filter(([, url]) => Boolean(url));
    if (!entries.length) return {};
    const checked = await Promise.all(
      entries.map(async ([label, url]) => [label, (await probeImage(url)) ? url : ""] as const)
    );
    return Object.fromEntries(checked.filter(([, url]) => Boolean(url)));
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
    state.stageCg = false;
    state.cgUrl = "";
    state.cgPrompt = "";
    state.sinceCg = 0;
    state.music = "theme";
    state.titleBg = "";
    state.sprites = {};
    state.spriteUrl = "";
    state.spritePosition = "center";
    clearPlayerLine();
    beginRun();
    state.voice = boot.character.voice || "";
    audio.stopVoice();
    void api.settings({ story: id }).catch(() => undefined);
    void warmTitleBackground();
    return true;
  }

  // ------------------------------------------------------------------ scenes
  /**
   * Show ``prompt`` on the stage, reusing the picture already on screen when
   * the scene key matches.
   *
   * ``quiet`` only warms the server-side cache (the title screen uses it) and
   * must not touch any stage state. ``kind: "cg"`` draws a full illustration
   * into its own slot — the background stays underneath, so an improvised CG
   * does not force a new background for the room the player is already in.
   */
  async function ensureBackground(
    prompt: string,
    key: string,
    opts: { quiet?: boolean; kind?: "bg" | "cg" } = {}
  ): Promise<string> {
    if (!prompt) return "";
    const kind = opts.kind === "cg" ? "cg" : "bg";
    if (opts.quiet) {
      if (!state.drawAvailable) return "";
      try {
        const first = await api.draw({ kind: "bg", prompt, scene: key, story_id: storyId });
        return (await resolveDraw(first, "bg")) || "";
      } catch {
        return "";
      }
    }
    if (kind === "cg") {
      if (!state.drawAvailable) {
        // No image model: do not blank the stage for an illustration that
        // will never arrive — put the sprite back instead.
        state.cgPrompt = prompt;
        state.stageCg = false;
        return "";
      }
      if (state.cgPrompt === prompt && state.cgUrl) return state.cgUrl;
      const token = (cgToken += 1);
      state.cgLoading = true;
      state.cgPrompt = prompt;
      try {
        const first = await api.draw({ kind: "cg", prompt, scene: key, story_id: storyId });
        const url = await resolveDraw(first, "cg");
        if (token !== cgToken) return "";
        if (url) {
          state.cgUrl = url;
          touchScene();
          return url;
        }
        // Drawing failed: the background stays and she steps back on stage,
        // rather than a bust-less empty frame with a dead CG slot.
        state.stageCg = false;
        return "";
      } catch (err) {
        if (token === cgToken) {
          state.stageCg = false;
          notify(`CG 生成失败：${(err as Error).message}`, "warn");
        }
        return "";
      } finally {
        if (token === cgToken) state.cgLoading = false;
      }
    }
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
        touchScene();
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
    // Only 4 sprite diffs exist on disk; a "shy" line reuses the smile one.
    const diff = diffOf(label);
    const cached = state.sprites[diff];
    if (cached) {
      state.spriteUrl = cached;
      return cached;
    }
    const token = (spriteToken += 1);
    state.spriteLoading = true;
    try {
      const first = await api.draw({ kind: "sprite", emotion: diff, story_id: storyId });
      const url = await resolveDraw(first, "sprite");
      if (token !== spriteToken) return "";
      if (url) {
        state.sprites[diff] = url;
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

  async function resolveDraw(first: DrawState, kind: "bg" | "cg" | "sprite"): Promise<string> {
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
        instruction: node.delivery || "",
        tts_language: state.ttsLanguage,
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

  // ------------------------------------------------------------------ music
  /**
   * Switch the background-music bed. ``mood`` is the semantic value the AI
   * writes into its JSON (theme / rain / festival / silence); empty means
   * "keep whatever is playing".
   */
  function applyMusic(mood: string) {
    const value = String(mood || "").trim().toLowerCase();
    if (!value) return;
    state.music = value;
    if (value === "silence" || value === "none" || value === "stop") {
      audio.stopBed("bgm", 1.2);
      return;
    }
    const cueKey = MUSIC_CUES[value] || value;
    const cue = boot.audio?.cues?.[cueKey];
    if (!cue) return;
    // Respect the player's BGM slider (including zero) — the bed's own gain
    // node is what the slider moves, so we only set the intro level here.
    const volume = Math.max(0, Math.min(1, (audio.state.bgmVolume ?? 0.35) * 0.9));
    void audio.playBed("bgm", cue.url, volume);
  }

  // ------------------------------------------------------------------- flow
  /**
   * Remember where the picture changed, so a finished run can be reread scene
   * by scene. ``at`` is the first log entry shown in this frame; a frame that
   * did not change only has its pictures refreshed. The mark mirrors the
   * stage as it is right now — a picture still being drawn is filled in by
   * ``touchScene`` when it arrives.
   */
  function noteScene(recorded = false) {
    const at = Math.max(0, state.history.length - (recorded ? 1 : 0));
    const last = sceneLog[sceneLog.length - 1];
    const same =
      last &&
      last.bg === state.bgKey &&
      last.cgPrompt === state.cgPrompt &&
      Boolean(last.cg) === state.stageCg;
    if (same && last) {
      last.bgUrl = state.bgUrl;
      last.cgUrl = state.stageCg ? state.cgUrl : "";
      return;
    }
    sceneLog.push({
      at,
      bg: state.bgKey,
      bgPrompt: state.bgPrompt,
      bgUrl: state.bgUrl,
      cg: state.stageCg,
      cgPrompt: state.cgPrompt,
      cgUrl: state.stageCg ? state.cgUrl : "",
    });
  }

  /** A picture arrived for the frame on screen: keep the current mark honest. */
  function touchScene() {
    const last = sceneLog[sceneLog.length - 1];
    if (!last) return;
    last.bgUrl = state.bgUrl;
    last.cgUrl = state.stageCg ? state.cgUrl : "";
    // The ending was archived while this picture was still being drawn.
    if (runArchived && lastEnding) scheduleArchive();
  }

  /** Keep the log within ``HISTORY_CAP`` by dropping its oldest entries. */
  function trimHistory() {
    const extra = state.history.length - HISTORY_CAP;
    if (extra <= 0) return;
    state.history.splice(0, extra);
    sceneLog = shiftScenes(sceneLog, extra);
  }

  /** Scene marks index into the log; keep them aligned after a trim. */
  function shiftScenes(marks: SceneMark[], offset: number): SceneMark[] {
    const moved = marks.map((mark) => ({ ...mark, at: Math.max(0, mark.at - offset) }));
    // Marks that now start at the same entry: the later frame is the one shown.
    return moved.filter((mark, index) => index === moved.length - 1 || moved[index + 1].at > mark.at);
  }

  /** The scene marks as they align with the trimmed log a save carries. */
  function savedScenes(): SceneMark[] {
    const offset = Math.max(0, state.history.length - SAVED_HISTORY);
    return shiftScenes(sceneLog, offset);
  }

  function applyNode(node: StoryNode, options: { record?: boolean; restore?: boolean } = {}) {
    state.node = node;
    state.nodeId = node.id;
    state.choices = node.type === "choice" ? node.options ?? [] : [];
    state.ending = node.type === "end";
    state.freeTurns = 0;
    // Ideas belong to the node that produced them.
    state.suggestions = [];
    const recorded = options.record !== false && Boolean(node.text);
    if (recorded) {
      state.history.push({
        role: "assistant",
        text: node.text,
        emotion: node.emotion,
        speaker: node.speaker || boot.character.display_name,
        at: Date.now(),
      });
      trimHistory();
    }
    if (node.sfx) audio.playCue(node.sfx);
    if (node.music) applyMusic(node.music);
    // A node either brings a new picture (``cg`` says whether people are in
    // it, ``cg_prompt`` says the illustration is its *own* picture) or keeps
    // the one on screen. A plain background resets the flag and puts the
    // sprite back; a choice or a bare line keeps the frame exactly as it is.
    //
    // Loading a save restores the frame that was actually on screen, and the
    // node only repeats its prompt — so the saved ``cg`` wins, otherwise a
    // CG slot would come back with a bust drawn over the illustration.
    const cgPrompt = String(node.cg_prompt || "").trim();
    if (node.cg) state.stageCg = true;
    else if (node.bg_prompt && !options.restore) {
      state.stageCg = false;
      state.cgUrl = "";
      state.cgPrompt = "";
    }
    // "Beats since the last CG" is counted per *beat* (one model continuation),
    // not per displayed line: a beat has 2~4 line nodes and counting each of
    // them made the cooldown expire after a single beat. The counter is bumped
    // once per generated beat in runBranch().
    if (!options.restore && cgPrompt) state.sinceCg = 0;
    if (node.emotion) {
      // A CG already has the character painted into the picture; loading a
      // bust on top of it would show her twice.
      if (!state.stageCg) void ensureSprite(node.emotion);
      audio.playEmotion(node.emotion, { volume: 0.6 });
    }
    if (node.position) {
      state.spritePosition = ["left", "center", "right"].includes(node.position)
        ? node.position
        : "center";
    }
    if (node.bg_prompt) {
      void ensureBackground(node.bg_prompt, node.bg || node.id);
    }
    if (cgPrompt && !options.restore) {
      // The illustration lives in its own slot: the background keeps drawing
      // (and keeps being inherited) underneath it.
      void ensureBackground(cgPrompt, node.id, { kind: "cg" });
    }
    stopVoice();
    if (node.type === "line") void speakCurrent();
    noteScene(recorded);
    // A finished run is archived before anything can reset the log. Loading a
    // save that sits on an ending must not archive it a second time.
    if (node.type === "end" && !options.restore && !runArchived) {
      runArchived = true;
      lastEnding = node;
      scheduleArchive();
    }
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
    state.stageCg = false;
    state.cgUrl = "";
    state.cgPrompt = "";
    state.sinceCg = 0;
    state.music = "theme";
    state.sprites = {};
    state.spriteUrl = "";
    state.spritePosition = "center";
    clearPlayerLine();
    beginRun();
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
      void runBranch(option.text, { defer: true, refine: true });
      return;
    }
    showPlayerLine(option.text, () => goTo(option.next));
    // Scripted branch: the next line is fixed, so refining only changes how
    // the player's own line reads (and what later beats remember). It must
    // never delay the transition.
    if (state.refineEnabled) void polishPlayerLine(option.text);
  }

  /**
   * Expand a one-line option into what the player actually says/does.
   *
   * A galgame option is a menu entry ("替她拎过那袋鸡蛋"); what the player
   * *does* is a sentence. The model rewrites the chosen option before it is
   * echoed on screen and before it is fed back as the cause of the next beat.
   */
  async function refineAction(text: string, tone = ""): Promise<string> {
    const value = String(text || "").trim();
    if (!value || !state.refineEnabled) return value;
    try {
      const res = await api.refine({
        ui_language: state.uiLanguage,
        story_id: storyId,
        node_id: state.nodeId,
        text: value,
        tone,
        history: publicHistory(12),
        affection: state.affection,
        bg_prompt: state.bgPrompt,
      });
      const refined = String(res.text || "").trim();
      return refined || value;
    } catch {
      return value; // an unreachable model must never block a choice
    }
  }

  /** Swap the raw option for its refined version, on screen and in the log. */
  function replacePlayerText(from: string, to: string) {
    if (!from || !to || from === to) return;
    if (state.playerLine && state.playerLine.text === from) {
      state.playerLine.text = to;
    }
    for (let index = state.history.length - 1; index >= 0; index -= 1) {
      const entry = state.history[index];
      if (entry.role === "user" && entry.text === from) {
        entry.text = to;
        break;
      }
    }
  }

  async function polishPlayerLine(text: string, tone = ""): Promise<string> {
    const refined = await refineAction(text, tone);
    replacePlayerText(text, refined);
    return refined;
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
  async function runBranch(action: string, options: { defer?: boolean; refine?: boolean; tone?: string } = {}) {
    if (state.branching) return;
    state.branching = true;
    stopVoice();
    const nodeId = state.nodeId;
    const onCg = state.stageCg;
    try {
      // Refine first: the beat must be written against what the player
      // actually does, not against the option label.
      let prompt = action;
      if (options.refine) {
        state.refining = true;
        prompt = await refineAction(action, options.tone || "");
        state.refining = false;
        replacePlayerText(action, prompt);
      }
      const res = await api.branch({
        ui_language: state.uiLanguage,
        story_id: storyId,
        node_id: nodeId,
        text: prompt,
        history: publicHistory(18),
        affection: state.affection,
        bg: state.bgKey,
        bg_prompt: state.bgPrompt,
        cg: onCg,
        since_cg: state.sinceCg,
      });
      const beat = res as unknown as BranchBeat;
      if (!beat.nodes || !beat.start) throw new Error("模型没有生成可用剧情");
      const target = story.value;
      if (target) target.nodes = { ...target.nodes, ...beat.nodes };
      const start = beat.start;
      const apply = () => {
        if (beat.offline) notify("模型暂时没接上，先给你一个过渡选项", "warn");
        else if (beat.scene?.cg_new) {
          notify("这一幕画成了一张 CG，正在绘制…", "info");
        } else if (beat.scene?.changed) {
          notify(beat.scene.cg ? "这一幕画成了一张 CG，正在绘制…" : "场景换了，正在画新的背景…", "info");
        }
        // One beat has passed since the previous illustration (or this beat
        // starts a fresh CG countdown at zero).
        state.sinceCg = beat.scene?.cg_new ? 0 : state.sinceCg + 1;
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
      state.refining = false;
      state.branching = false;
    }
  }

  /**
   * "生成结局": the player decides the daily route should close here. The model
   * writes the final scene and marks it as an ``end`` node; if the model is
   * unreachable the backend falls back to the script's own ending text.
   */
  async function generateEnding(): Promise<boolean> {
    if (state.branching || state.ending || !state.branchEnabled) return false;
    const node = state.node;
    if (!node || node.type === "end") return false;
    state.branching = true;
    stopVoice();
    audio.playCue("confirm");
    try {
      const res = await api.branch({
        ui_language: state.uiLanguage,
        story_id: storyId,
        node_id: state.nodeId,
        text: "（在这里为这段故事收束，写一个结局）",
        history: publicHistory(24),
        affection: state.affection,
        bg: state.bgKey,
        bg_prompt: state.bgPrompt,
        cg: state.stageCg,
        since_cg: state.sinceCg,
        ending: true,
      });
      const beat = res as unknown as BranchBeat;
      if (!beat.nodes || !beat.start) throw new Error("模型没有生成可用结局");
      const target = story.value;
      if (target) target.nodes = { ...target.nodes, ...beat.nodes };
      if (beat.offline) notify("模型暂时没接上，先用剧本里的结局收尾", "warn");
      clearPlayerLine();
      goTo(beat.start);
      return true;
    } catch (err) {
      notify(`生成结局失败：${(err as Error).message}`, "warn");
      audio.playCue("error");
      return false;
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
        ui_language: state.uiLanguage,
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
        ui_language: state.uiLanguage,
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
  /**
   * Archive the run that just ended, so "再读一遍" can start clean without
   * taking the story that was played with it. Sent right away (the text is
   * complete) and again when a picture that was still drawing arrives —
   * the server updates the same id instead of adding a second copy.
   */
  function scheduleArchive() {
    if (archiveTimer) window.clearTimeout(archiveTimer);
    archiveTimer = window.setTimeout(() => {
      archiveTimer = null;
      void archiveRun();
    }, 600);
  }

  async function archiveRun() {
    const node = lastEnding;
    if (!node || !state.history.length) return;
    try {
      const res = await api.saveReplay(storyId, {
        id: runId,
        story_id: storyId,
        story_title: story.value?.title || "",
        character: boot.character.display_name,
        ended_at: new Date().toISOString(),
        ending_title: node.ending_title || "",
        ending_branch: node.ending_branch || "",
        ending_text: node.text || "",
        affection: state.affection,
        line: state.line,
        elapsed: Math.round((Date.now() - startedAt) / 1000),
        history: state.history.map((entry) => ({
          role: entry.role,
          text: entry.text,
          speaker: entry.speaker,
          emotion: entry.emotion,
          at: entry.at,
        })),
        scenes: sceneLog.map((mark) => ({ ...mark })),
      });
      if (!res.ok) return;
      if (state.archived) return;
      state.archived = true;
      notify("这段故事已收进「绘卷回廊 · 场景回顾」", "good");
    } catch {
      // Archiving is best effort: the ending must never be blocked by it.
    }
  }

  function snapshot(): SaveState {
    return {
      story_id: storyId,
      node_id: state.nodeId,
      line: state.line,
      affection: state.affection,
      history: state.history.slice(-SAVED_HISTORY),
      run_id: runId,
      scenes: savedScenes(),
      // The frame the player is looking at travels with the save: which
      // background (key + prompt + picture), whether it is a CG, every sprite
      // expression already drawn, and which one is on stage right now. The
      // backend pins the pictures so a trimmed cache cannot blank the slot.
      scene: {
        bg: state.bgKey,
        bgUrl: state.bgUrl,
        bgPrompt: state.bgPrompt,
        cg: state.stageCg,
        cgUrl: state.stageCg ? (state.cgUrl || (state.cgPrompt ? "" : state.bgUrl)) : "",
        cgPrompt: state.stageCg ? state.cgPrompt : "",
        sinceCg: state.sinceCg,
        sprite: { ...state.sprites },
        spriteActive: state.spriteEmotion,
        music: state.music,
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
    // Any draw started before the load — the title screen warming its own
    // background, or the scene the player just left — would land on top of
    // the restored frame. Bump the tokens so those results are discarded.
    bgToken += 1;
    cgToken += 1;
    spriteToken += 1;
    state.bgLoading = false;
    state.cgLoading = false;
    state.spriteLoading = false;
    state.affection = Number(data.affection) || 0;
    state.line = Number(data.line) || 1;
    state.history = Array.isArray(data.history) ? data.history : [];
    // The run continues from the save: same id, same scene marks. A save
    // written before either existed starts a fresh archive identity.
    const marks = Array.isArray(data.scenes)
      ? data.scenes.filter((mark: SceneMark) => mark && Number.isFinite(mark.at))
      : [];
    sceneLog = marks.map((mark: SceneMark) => ({ ...mark }));
    runId = String(data.run_id || "") || newRunId();
    runArchived = false;
    lastEnding = null;
    state.archived = false;
    const scene = data.scene || {};
    state.bgKey = scene.bg || "";
    state.bgPrompt = scene.bgPrompt || "";
    state.stageCg = Boolean(scene.cg);
    state.cgPrompt = String(scene.cgPrompt || "");
    state.sinceCg = Number(scene.sinceCg) || 0;
    state.music = scene.music || "theme";
    state.bgUrl = "";
    state.cgUrl = "";
    // Sprites and the background are pictures: verify them, because a slot
    // whose files were trimmed (or a save written before pictures were
    // pinned) would otherwise restore a black stage.
    state.sprites = await liveSprites(scene.sprite || {});
    state.spriteUrl = "";
    state.spriteEmotion = String(scene.spriteActive || "") || "normal";
    const savedBg = String(scene.bgUrl || "");
    const savedCg = String(scene.cgUrl || "");
    if (savedBg && (await probeImage(savedBg))) {
      state.bgUrl = savedBg;
    } else if (savedBg) {
      notify("存档里的这张图已经不在了，正在按原来的画面重画…", "warn");
    }
    if (savedCg && (await probeImage(savedCg))) {
      state.cgUrl = savedCg;
    } else if (savedCg) {
      notify("存档里的这张 CG 已经不在了，正在按照原来的画面重画…", "warn");
    }
    const node = nodes()[data.node_id];
    if (!node) {
      notify("这段存档里的剧情已经找不到了，从本幕开场重新开始", "warn");
      if (!state.bgUrl && state.bgPrompt) {
        void ensureBackground(state.bgPrompt, state.bgKey || "restore");
      }
      const start = story.value?.start;
      if (start && nodes()[start]) goTo(start);
      return false;
    }
    const hadScenes = sceneLog.length > 0;
    applyNode(node, { record: false, restore: true });
    // An older save carries no scene marks: the frame just restored belongs to
    // the tail of its log, not to an entry after it.
    if (!hadScenes && sceneLog.length === 1) {
      sceneLog[0].at = Math.max(0, state.history.length - 1);
    }
    // A node that brings its own prompt already asked for a draw; a choice or
    // ending node does not, so the restored scene needs one explicitly.
    if (!state.bgUrl && state.bgPrompt && !state.bgLoading) {
      void ensureBackground(state.bgPrompt, state.bgKey || "restore");
    }
    // The illustration is its own file: redraw it when it is gone, and never
    // re-draw it when it survived (that would cost a generation per load).
    if (state.stageCg && !state.cgUrl && state.cgPrompt && !state.cgLoading) {
      void ensureBackground(state.cgPrompt, "restore-cg", { kind: "cg" });
    }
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

  async function setLanguage(key: "ui_language" | "tts_language", value: "zh" | "ja") {
    if (key === "ui_language") {
      state.uiLanguage = value;
      stopVoice();
      await loadStory(storyId);
      if (state.nodeId && nodes()[state.nodeId]) applyNode(nodes()[state.nodeId]);
    } else {
      state.ttsLanguage = value;
      stopVoice();
    }
    await saveSettings({ [key]: value });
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
    generateEnding,
    leaveFree,
    switchStory,
    saveSlot,
    loadSlot,
    deleteSlot,
    applySave,
    saveSettings,
    setLanguage,
    snapshot,
    notify,
    ensureSprite,
    ensureBackground,
    applyMusic,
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
