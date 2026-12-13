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
}

export interface StorySummary {
  id: string;
  title: string;
  subtitle: string;
  nodes: number;
  character: string;
  tagline: string;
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

export interface StoryNode {
  id: string;
  type: "line" | "choice" | "free" | "end";
  speaker: string;
  emotion: string;
  text: string;
  next: string;
  sfx: string;
  bg: string;
  bg_prompt: string;
  sprite_prompt: string;
  options?: StoryOption[];
  prompt?: string;
  hint?: string;
  placeholder?: string;
  max_turns?: number;
  allow_custom?: boolean;
  custom_hint?: string;
  custom_placeholder?: string;
}

export interface Story {
  id: string;
  title: string;
  subtitle: string;
  start: string;
  affection_max: number;
  character?: StoryCharacter;
  nodes: Record<string, StoryNode>;
  warnings?: string[];
}

export interface BranchBeat {
  nodes: Record<string, StoryNode>;
  start: string;
  offline?: boolean;
  error?: string;
  /** Whether this beat moved to a different place (and so redraws the bg). */
  scene?: { changed: boolean; bg?: string; bg_prompt?: string };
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
  auto_play: boolean;
  auto_delay: number;
  autodraw: boolean;
  show_affection: boolean;
  fullscreen_hint: boolean;
  tts_auto: boolean;
  tts_volume: number;
  tts_voice: string;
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
  scene?: { bg?: string; bgUrl?: string; sprite?: Record<string, string> };
}

export interface HistoryEntry {
  role: "user" | "assistant";
  text: string;
  emotion?: string;
  speaker?: string;
  at?: number;
}

export interface SaveState {
  story_id: string;
  node_id: string;
  line: number;
  affection: number;
  history: HistoryEntry[];
  scene: {
    bg?: string;
    bgUrl?: string;
    bgPrompt?: string;
    sprite?: Record<string, string>;
  };
  free_turns?: number;
  elapsed?: number;
}

export interface AutodrawJob {
  key: string;
  state: "running" | "done" | "failed";
  kind: "bg" | "sprite";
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
  gallery: { name: string; url: string; size: number; mtime: number }[];
  llm: { available: boolean };
  tts: TTSStatus;
  branch: {
    enabled: boolean;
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
