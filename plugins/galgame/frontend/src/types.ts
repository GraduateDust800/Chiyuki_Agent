export interface Character {
  name: string;
  display_name: string;
  address_user: string;
  emotions: string[];
  portrait_prompt: string;
  voice: string;
  story_id: string;
  persona?: string;
  tagline?: string;
}

export interface EndingBranch {
  id: string;
  title: string;
  /** Lowest affection that unlocks this branch. */
  min_affection: number;
  /** Upper bound (inclusive); null/undefined means no upper limit. */
  max_affection?: number | null;
  /** Branch-specific tone guidance on top of the common hint. */
  hint?: string;
  /** Fallback text used when the model is unreachable. */
  fallback?: string;
}

export interface StoryEnding {
  enabled: boolean;
  /** The model may close the story on its own after this many beats. */
  after_lines: number;
  affection: number;
  /** Tone guidance for the generated finale. */
  hint: string;
  /** Used when the model is unreachable but the player asked for an ending. */
  fallback: string;
  /** Different endings selected by the player's affection. */
  branches?: EndingBranch[];
}

export interface StoryMeta {
  id: string;
  title: string;
  subtitle: string;
  start: string;
  affection_max: number;
  node_count: number;
  warnings: string[];
  character: string;
  tagline: string;
  ending?: StoryEnding;
}

export interface StorySummary {
  id: string;
  title: string;
  subtitle: string;
  nodes: number;
  character: string;
  tagline: string;
  /** This script lets the player (and the model) close the story with AI. */
  ending?: boolean;
}

export interface StoryCharacter {
  name: string;
  display_name: string;
  address_user: string;
  sprite_prompt: string;
  voice: string;
  persona_id: string;
  persona: string;
  tagline: string;
}

export interface StoryOption {
  text: string;
  next: string;
  affection: number;
  sfx?: string;
  /** No static target: picking it asks the model to improvise the next beat. */
  dynamic?: boolean;
}

/** One actor the AI put on stage for a beat. */
export interface CastMember {
  name: string;
  emotion?: string;
  action?: string;
}

export interface StoryNode {
  id: string;
  type: "line" | "choice" | "free" | "end";
  speaker: string;
  emotion: string;
  /** Stage slot of the sprite: left / center / right (sticky when omitted). */
  position?: string;
  text: string;
  next: string;
  sfx: string;
  bg: string;
  bg_prompt: string;
  sprite_prompt: string;
  /** Stage action shown with the line; never read out loud. */
  action?: string;
  /** Per-line voice direction for the TTS model (optional). */
  delivery?: string;
  /** Music mood: theme / rain / festival / silence; empty means "keep". */
  music?: string;
  /** True for AI-written third-person narration (no sprite/TTS). */
  narration?: boolean;
  /** The picture itself contains people, so the sprite steps aside. */
  cg?: boolean;
  /** The illustration's own prompt (a CG that did not change the scene). */
  cg_prompt?: string;
  /** How many beats this CG has been held; the server retires it. */
  cg_hold?: number;
  /** A natural place for the model to close the story. */
  finale?: boolean;
  /** Who is on stage and what they are doing (AI beats only). */
  cast?: CastMember[];
  options?: StoryOption[];
  prompt?: string;
  hint?: string;
  placeholder?: string;
  max_turns?: number;
  allow_custom?: boolean;
  custom_hint?: string;
  custom_placeholder?: string;
  /** Ending branch metadata on an ``end`` node (set by the backend). */
  ending_branch?: string;
  ending_title?: string;
}

export interface Story {
  id: string;
  title: string;
  subtitle: string;
  start: string;
  affection_max: number;
  character?: StoryCharacter;
  ending?: StoryEnding;
  nodes: Record<string, StoryNode>;
  warnings?: string[];
}

export interface BranchBeat {
  nodes: Record<string, StoryNode>;
  start: string;
  offline?: boolean;
  error?: string;
  /** Whether this beat moved to a different place (and so redraws the bg). */
  scene?: {
    changed: boolean;
    bg?: string;
    bg_prompt?: string;
    cg?: boolean;
    /** A new illustration that did *not* need the place to change. */
    cg_new?: boolean;
  };
  /** Music mood the model picked for this beat ("" = unchanged). */
  music?: string;
  /** Narration the model wrote, if any. */
  narration?: string;
  cast?: CastMember[];
}

/** One actor the AI painted into a CG scene. */
export interface SceneCharacter {
  name: string;
  action?: string;
  position?: string;
}

/** One thing the player could do next, offered by the model. */
export interface SuggestedAction {
  text: string;
  tone?: string;
}

export interface SuggestResponse {
  ok: boolean;
  options: SuggestedAction[];
  offline?: boolean;
  disabled?: boolean;
  error?: string;
}

export interface Voice {
  id: string;
  name: string;
  description?: string;
  scene?: string;
  source: "system" | "cloned" | string;
  created_at?: number;
}

export interface VoicesResponse {
  ok: boolean;
  available: boolean;
  provider: string;
  model?: string;
  clone_supported: boolean;
  voices: Voice[];
  error?: string;
}

export interface TTSStatus {
  available: boolean;
  enabled: boolean;
  provider: string;
  mode: string;
  model: string;
  clone_model?: string;
  base_url?: string;
  voice: string;
  auto_play: boolean;
  clone_supported: boolean;
  /** StepFun 2.5 / 3 only: per-line ``delivery`` cues are accepted. */
  line_instruction?: boolean;
  cloned_voices: number;
  cache?: { files: number; bytes: number };
  error: string;
}

export interface AudioCue {
  url: string;
  volume: number;
  maxMs: number;
  loop: boolean;
}

export interface AudioManifest {
  mode: "blue_archive" | "synth";
  pack?: {
    note?: string;
    source?: string;
    items?: { file: string; zh: string; kind: string; duration: number | null }[];
  };
  cues: Record<string, AudioCue>;
  emotions: Record<string, { url: string; cue: string }>;
}

export interface BootSettings {
  bgm_volume: number;
  sfx_volume: number;
  text_speed: number;
  /** How many lines of dialogue fit on one page before "click to continue". */
  text_page_lines: number;
  auto_play: boolean;
  auto_delay: number;
  autodraw: boolean;
  show_affection: boolean;
  fullscreen_hint: boolean;
  tts_auto: boolean;
  tts_volume: number;
  tts_voice: string;
  ui_language: "zh" | "ja";
  tts_language: "zh" | "ja";
  story?: string;
}

export interface SaveSummary {
  slot: string;
  updated_at: string;
  story_id: string;
  node_id: string;
  line: number;
  affection: number;
  preview: string;
  scene?: {
    bg?: string;
    bgUrl?: string;
    /** The frame is a CG (people painted in), so no bust is shown. */
    cg?: boolean;
    cgUrl?: string;
    cgPrompt?: string;
    sprite?: Record<string, string>;
    spriteActive?: string;
    music?: string;
  };
}

export interface HistoryEntry {
  role: "user" | "assistant";
  text: string;
  emotion?: string;
  speaker?: string;
  at?: number;
}

/** One frame of a playthrough: from this log entry on, the stage looked like this. */
export interface SceneMark {
  /** Index of the first ``history`` entry shown in this scene. */
  at: number;
  bg?: string;
  bgPrompt?: string;
  bgUrl?: string;
  cg?: boolean;
  cgPrompt?: string;
  cgUrl?: string;
}

/** A playthrough that reached an ending, archived under 绘卷回廊 · 场景回顾. */
export interface ReplaySummary {
  id: string;
  story_id: string;
  story_title: string;
  character: string;
  ended_at: string;
  ending_title: string;
  ending_branch: string;
  /** The ending line, clipped. */
  preview: string;
  affection: number;
  line: number;
  elapsed: number;
  /** How many log entries the run has. */
  lines: number;
  /** Picture of the last scene that had one. */
  cover: string;
}

export interface ReplayRun extends ReplaySummary {
  history: HistoryEntry[];
  scenes: SceneMark[];
  ending_text: string;
  /** The rolling 前情提要 at the time the run ended. */
  summary: string;
}

export interface GalleryItem {
  name: string;
  url: string;
  size: number;
  mtime: number;
  /** Which gallery tab the picture belongs to. */
  kind?: "sprite" | "cg" | "bg";
}

export type GalleryTab = "sprite" | "cg" | "bg" | "replays";

export interface SaveState {
  story_id: string;
  node_id: string;
  line: number;
  affection: number;
  history: HistoryEntry[];
  /** Identifies the playthrough, so a finished run is archived exactly once. */
  run_id?: string;
  /** Where the picture changed, aligned with the (trimmed) ``history``. */
  scenes?: SceneMark[];
  scene: {
    bg?: string;
    bgUrl?: string;
    bgPrompt?: string;
    cg?: boolean;
    /** Where a CG's picture lives (same file as ``bgUrl`` when it is a CG). */
    cgUrl?: string;
    /** The illustration's own prompt, so a lost file can be redrawn. */
    cgPrompt?: string;
    /** Beats since the last fresh CG (paces the model's illustrations). */
    sinceCg?: number;
    sprite?: Record<string, string>;
    /** The expression that was on stage when the save was written. */
    spriteActive?: string;
    music?: string;
  };
  free_turns?: number;
  elapsed?: number;
}

export interface AutodrawJob {
  key: string;
  state: "running" | "done" | "failed";
  kind: "bg" | "cg" | "sprite";
  scene: string;
  url: string;
  reason: string;
  elapsed: number;
}

export interface Bootstrap {
  ok: boolean;
  character: Character;
  story: StoryMeta;
  stories: StorySummary[];
  settings: BootSettings;
  saves: SaveSummary[];
  audio: AudioManifest;
  autodraw: {
    available: boolean;
    enabled: boolean;
    error: string;
    model: string;
    jobs: AutodrawJob[];
  };
  gallery: GalleryItem[];
  llm: {
    available: boolean;
    model?: string;
    provider?: string;
    preset?: string;
    warning?: string;
    error?: string;
  };
  tts: TTSStatus;
  branch: {
    enabled: boolean;
    /** The model may paint people into the picture (a CG). */
    cg?: boolean;
    /** Chosen options are expanded by the model before feeding the next beat. */
    refine?: { enabled: boolean };
    suggest?: { enabled: boolean; count: number };
  };
}

export interface DrawState {
  state: "done" | "running" | "failed" | "disabled";
  url?: string;
  key?: string;
  reason?: string;
  cached?: boolean;
}
