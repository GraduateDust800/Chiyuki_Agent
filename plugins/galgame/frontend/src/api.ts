import type {
  Bootstrap,
  BranchBeat,
  Character,
  DrawState,
  GalleryItem,
  ReplayRun,
  ReplaySummary,
  SaveSummary,
  Story,
  StoryMeta,
  SuggestResponse,
  VoicesResponse,
} from "./types";

async function json<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!res.ok) {
    let detail = "";
    try {
      const body = await res.json();
      detail = body?.error || body?.detail || "";
    } catch {
      /* ignore */
    }
    throw new Error(detail || `${res.status} ${res.statusText}`);
  }
  return (await res.json()) as T;
}

export const api = {
  bootstrap: () => json<Bootstrap>("/api/bootstrap"),

  story: (id: string, language = "") =>
    json<{ ok: boolean; story: Story; meta: StoryMeta; character: Character }>(
      `/api/story/${encodeURIComponent(id)}${language ? `?language=${encodeURIComponent(language)}` : ""}`
    ),

  saves: (storyId = "") =>
    json<{ ok: boolean; story_id: string; saves: SaveSummary[] }>(
      `/api/saves${storyId ? `?story_id=${encodeURIComponent(storyId)}` : ""}`
    ),

  save: (slot: string, state: unknown, storyId = "") =>
    json<{ ok: boolean; saves: SaveSummary[] }>("/api/save", {
      method: "POST",
      body: JSON.stringify({ slot, state, story_id: storyId }),
    }),

  load: (slot: string, storyId = "") =>
    json<{ ok: boolean; save: any }>("/api/save/load", {
      method: "POST",
      body: JSON.stringify({ slot, story_id: storyId }),
    }),

  deleteSave: (slot: string, storyId = "") =>
    json<{ ok: boolean; saves: SaveSummary[] }>("/api/save/delete", {
      method: "POST",
      body: JSON.stringify({ slot, story_id: storyId }),
    }),

  settings: (patch: Record<string, unknown>) =>
    json<{ ok: boolean; settings: any }>("/api/settings", {
      method: "POST",
      body: JSON.stringify({ patch }),
    }),

  free: (payload: {
    story_id: string;
    node_id: string;
    text: string;
    history: unknown;
    ui_language?: "zh" | "ja";
  }) =>
    json<{ ok: boolean; text: string; emotion: string; offline?: boolean; error?: string }>(
      "/api/free",
      { method: "POST", body: JSON.stringify(payload) }
    ),

  branch: (payload: {
    story_id: string;
    node_id: string;
    text: string;
    history: unknown;
    affection: number;
    ui_language?: "zh" | "ja";
    /** The background currently on screen, so the next beat can stay put. */
    bg?: string;
    bg_prompt?: string;
    /** Whether the frame on screen is a CG (keeps the sprite out). */
    cg?: boolean;
    /** Ask the model to close the story *now* ("生成结局"). */
    ending?: boolean;
    /** Beats since the last CG, so the model can pace illustrations. */
    since_cg?: number;
  }) =>
    json<{ ok: boolean } & BranchBeat>("/api/branch", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  /** Expand a chosen option into what the player actually says/does. */
  refine: (payload: {
    story_id: string;
    node_id: string;
    text: string;
    history: unknown;
    affection?: number;
    ui_language?: "zh" | "ja";
    tone?: string;
    bg_prompt?: string;
  }) =>
    json<{ ok: boolean; text: string; offline?: boolean; disabled?: boolean; error?: string }>(
      "/api/refine",
      { method: "POST", body: JSON.stringify(payload) }
    ),

  suggest: (payload: {
    story_id: string;
    node_id: string;
    history: unknown;
    affection?: number;
    ui_language?: "zh" | "ja";
    avoid?: string[];
    bg_prompt?: string;
  }) =>
    json<SuggestResponse>("/api/suggest", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  draw: (payload: {
    kind: "bg" | "cg" | "sprite";
    prompt?: string;
    emotion?: string;
    scene?: string;
    story_id?: string;
  }) =>
    json<{ ok: boolean } & DrawState>("/api/autodraw", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  drawJob: (key: string) =>
    json<{ ok: boolean; job: DrawState & { elapsed: number; scene: string; kind: string } }>(
      `/api/autodraw/job/${encodeURIComponent(key)}`
    ),

  drawStatus: () => json<{ ok: boolean; available: boolean; enabled: boolean; jobs: any[] }>(
    "/api/autodraw/status"
  ),

  // --------------------------------------------------------------- gallery
  /** Every cached illustration, with the tab (sprite / cg / bg) it belongs to. */
  gallery: () => json<{ ok: boolean; items: GalleryItem[] }>("/api/gallery"),

  replays: (storyId = "") =>
    json<{ ok: boolean; story_id: string; replays: ReplaySummary[] }>(
      `/api/replays${storyId ? `?story_id=${encodeURIComponent(storyId)}` : ""}`
    ),

  replay: (storyId: string, id: string) =>
    json<{ ok: boolean; replay: ReplayRun }>(
      `/api/replay/${encodeURIComponent(storyId)}/${encodeURIComponent(id)}`
    ),

  /** Archive the run that just ended; re-sending the same ``id`` updates it. */
  saveReplay: (storyId: string, run: unknown) =>
    json<{ ok: boolean; disabled?: boolean; error?: string }>(
      "/api/replay",
      { method: "POST", body: JSON.stringify({ story_id: storyId, run }) }
    ),

  deleteReplay: (storyId: string, id: string) =>
    json<{ ok: boolean; replays: ReplaySummary[] }>("/api/replay/delete", {
      method: "POST",
      body: JSON.stringify({ story_id: storyId, id }),
    }),

  // --------------------------------------------------------------- voice
  ttsSpeak: (payload: {
    text: string;
    emotion?: string;
    voice?: string;
    story_id?: string;
    /** Per-line voice direction; ignored by models without ``instruction``. */
    instruction?: string;
    tts_language?: "zh" | "ja";
  }) =>
    json<{
      ok: boolean;
      url?: string;
      provider?: string;
      cached?: boolean;
      error?: string;
      text?: string;
    }>("/api/tts/speak", { method: "POST", body: JSON.stringify(payload) }),

  ttsVoices: (refresh = false) =>
    json<VoicesResponse>(`/api/tts/voices${refresh ? "?refresh=1" : ""}`),

  ttsClone: (payload: { name: string; audio: string; text?: string }) =>
    json<{ ok: boolean; voice?: { id: string; name: string }; error?: string; duplicated?: boolean }>(
      "/api/tts/clone",
      { method: "POST", body: JSON.stringify(payload) }
    ),

  ttsPreview: (payload: { sample_text: string; audio?: string; text?: string; voice?: string }) =>
    json<{ ok: boolean; url?: string; text?: string; error?: string }>("/api/tts/preview", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  ttsVoice: (voice: string) =>
    json<{ ok: boolean; settings: any }>("/api/tts/voice", {
      method: "POST",
      body: JSON.stringify({ voice }),
    }),
};
