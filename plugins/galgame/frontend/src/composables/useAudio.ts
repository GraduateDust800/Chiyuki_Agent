import { reactive } from "vue";
import type { AudioCue, AudioManifest } from "@/types";

type BedName = "bgm" | "ambient";

interface Bed {
  source: AudioBufferSourceNode | null;
  gain: GainNode | null;
  url: string;
  volume: number;
}

/**
 * One Web Audio graph for the whole game.
 *
 * - every cue is decoded once and cached by URL;
 * - a cue may be *trimmed* (``maxMs``) so a 1.7 s emotion line becomes a
 *   200 ms UI click instead of a monologue;
 * - beds (bgm / rain) crossfade instead of snapping;
 * - the context is created lazily on the first user gesture, because browsers
 *   refuse to start audio before that.
 */
class AudioEngine {
  ctx: AudioContext | null = null;
  master: GainNode | null = null;
  sfxGain: GainNode | null = null;
  bgmGain: GainNode | null = null;
  ambientGain: GainNode | null = null;
  voiceGain: GainNode | null = null;

  readonly state = reactive({
    ready: false,
    muted: false,
    unlocked: false,
    bgmVolume: 0.35,
    sfxVolume: 0.6,
    voiceVolume: 0.9,
    speaking: false,
    lastCue: "",
  });

  private voiceSource: AudioBufferSourceNode | null = null;

  private manifest: AudioManifest | null = null;
  private buffers = new Map<string, AudioBuffer>();
  private loading = new Map<string, Promise<AudioBuffer | null>>();
  private beds: Record<BedName, Bed> = {
    bgm: { source: null, gain: null, url: "", volume: 0.35 },
    ambient: { source: null, gain: null, url: "", volume: 0.25 },
  };
  private unlockHooked = false;

  configure(manifest: AudioManifest, volumes: { bgm: number; sfx: number }) {
    this.manifest = manifest;
    this.state.bgmVolume = volumes.bgm;
    this.state.sfxVolume = volumes.sfx;
    if (this.bgmGain && this.ctx) {
      this.bgmGain.gain.value = this.state.muted ? 0 : volumes.bgm;
    }
    this.hookUnlock();
  }

  /** Browsers gate audio behind a gesture: retry on the first interaction. */
  hookUnlock() {
    if (this.unlockHooked) return;
    this.unlockHooked = true;
    const unlock = () => {
      this.unlock();
      window.removeEventListener("pointerdown", unlock);
      window.removeEventListener("keydown", unlock);
    };
    window.addEventListener("pointerdown", unlock, { once: true });
    window.addEventListener("keydown", unlock, { once: true });
  }

  unlock() {
    if (this.state.unlocked) {
      if (this.ctx?.state === "suspended") void this.ctx.resume();
      return;
    }
    try {
      const Ctor = window.AudioContext || (window as any).webkitAudioContext;
      if (!Ctor) return;
      this.ctx = new Ctor();
      this.master = this.ctx.createGain();
      this.master.gain.value = this.state.muted ? 0 : 1;
      this.master.connect(this.ctx.destination);

      this.sfxGain = this.ctx.createGain();
      this.sfxGain.gain.value = this.state.sfxVolume;
      this.sfxGain.connect(this.master);

      this.bgmGain = this.ctx.createGain();
      this.bgmGain.gain.value = this.state.bgmVolume;
      this.bgmGain.connect(this.master);

      this.ambientGain = this.ctx.createGain();
      this.ambientGain.gain.value = 0.22;
      this.ambientGain.connect(this.master);

      // The character's voice has its own bus: it must not ride the sfx
      // slider (a player may want quiet UI clicks with a clear voice).
      this.voiceGain = this.ctx.createGain();
      this.voiceGain.gain.value = 1;
      this.voiceGain.connect(this.master);

      this.state.unlocked = true;
      this.state.ready = true;
      if (this.ctx.state === "suspended") void this.ctx.resume();
    } catch {
      this.state.ready = false;
    }
  }

  setVolumes(bgm: number, sfx: number) {
    this.state.bgmVolume = this.clamp(bgm);
    this.state.sfxVolume = this.clamp(sfx);
    if (this.ctx && this.bgmGain && this.sfxGain) {
      const now = this.ctx.currentTime;
      this.bgmGain.gain.cancelScheduledValues(now);
      this.bgmGain.gain.linearRampToValueAtTime(
        this.state.muted ? 0 : this.state.bgmVolume * 0.9,
        now + 0.2
      );
      this.sfxGain.gain.linearRampToValueAtTime(
        this.state.muted ? 0 : this.state.sfxVolume,
        now + 0.2
      );
    }
  }

  toggleMute(): boolean {
    this.state.muted = !this.state.muted;
    if (this.ctx && this.master) {
      const now = this.ctx.currentTime;
      this.master.gain.cancelScheduledValues(now);
      this.master.gain.linearRampToValueAtTime(this.state.muted ? 0 : 1, now + 0.15);
    }
    return this.state.muted;
  }

  cueInfo(name: string): AudioCue | null {
    if (!name) return null;
    return this.manifest?.cues?.[name] || null;
  }

  /** Play a semantic cue (``click`` / ``page`` / ``bell`` …). */
  playCue(name: string, opts: { volume?: number; maxMs?: number; rate?: number } = {}) {
    const cue = this.cueInfo(name);
    if (!cue) {
      if (name) void this.playEmotion(name, opts);
      return;
    }
    void this.playUrl(cue.url, {
      volume: cue.volume * (opts.volume ?? 1),
      maxMs: opts.maxMs ?? cue.maxMs,
      rate: opts.rate,
    });
    this.state.lastCue = name;
  }

  /** Play the *voice* clip bound to an emotion label. */
  async playEmotion(emotion: string, opts: { volume?: number } = {}) {
    const entry = this.manifest?.emotions?.[emotion];
    if (!entry) return;
    await this.playUrl(entry.url, { volume: 0.7 * (opts.volume ?? 1) });
    this.state.lastCue = emotion;
  }

  async playUrl(
    url: string,
    opts: { volume?: number; maxMs?: number; rate?: number } = {}
  ) {
    if (!url) return;
    this.unlock();
    if (!this.ctx || !this.sfxGain) return;
    const buffer = await this.load(url);
    if (!buffer) return;
    const source = this.ctx.createBufferSource();
    source.buffer = buffer;
    if (opts.rate) source.playbackRate.value = opts.rate;

    const gain = this.ctx.createGain();
    const volume = this.clamp((opts.volume ?? 1) * (this.state.muted ? 0 : 1));
    const now = this.ctx.currentTime;
    const trim = opts.maxMs && opts.maxMs > 0 ? opts.maxMs / 1000 : 0;
    const natural = buffer.duration / (opts.rate || 1);
    const length = trim ? Math.min(trim, natural) : natural;

    gain.gain.setValueAtTime(0, now);
    gain.gain.linearRampToValueAtTime(volume, now + 0.012);
    // Fade the tail so a trimmed clip never ends with a click.
    gain.gain.setValueAtTime(volume, now + Math.max(0.02, length - 0.05));
    gain.gain.linearRampToValueAtTime(0, now + length);

    source.connect(gain);
    gain.connect(this.sfxGain);
    source.start(now);
    source.stop(now + length + 0.02);
  }

  setVoiceVolume(volume: number) {
    this.state.voiceVolume = this.clamp(volume);
  }

  /**
   * Play one synthesized line. Any line already speaking is cut first, so
   * clicking through dialogue quickly never stacks voices.
   */
  async playVoice(url: string, volume?: number): Promise<boolean> {
    if (!url) return false;
    this.unlock();
    if (!this.ctx || !this.voiceGain) return false;
    const buffer = await this.load(url);
    if (!buffer) return false;
    this.stopVoice();
    const source = this.ctx.createBufferSource();
    source.buffer = buffer;
    const gain = this.ctx.createGain();
    gain.gain.value = this.clamp(volume ?? this.state.voiceVolume);
    source.connect(gain);
    gain.connect(this.voiceGain);
    source.onended = () => {
      if (this.voiceSource === source) {
        this.voiceSource = null;
        this.state.speaking = false;
      }
    };
    this.voiceSource = source;
    this.state.speaking = true;
    source.start();
    return true;
  }

  stopVoice() {
    const source = this.voiceSource;
    this.voiceSource = null;
    this.state.speaking = false;
    if (!source) return;
    try {
      source.stop();
    } catch {
      /* already stopped */
    }
  }

  /** A very short synth tick for the typewriter (cheap, no decode). */
  typeTick(pitch = 1500, gainValue = 0.02) {
    if (!this.ctx || !this.sfxGain || this.state.muted) return;
    const now = this.ctx.currentTime;
    const osc = this.ctx.createOscillator();
    const gain = this.ctx.createGain();
    osc.type = "triangle";
    osc.frequency.setValueAtTime(pitch, now);
    gain.gain.setValueAtTime(0, now);
    gain.gain.linearRampToValueAtTime(gainValue * this.state.sfxVolume * 3, now + 0.004);
    gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.045);
    osc.connect(gain);
    gain.connect(this.sfxGain);
    osc.start(now);
    osc.stop(now + 0.05);
  }

  /** Crossfade a looping bed (bgm / rain). */
  async playBed(kind: BedName, url: string, volume: number) {
    if (!url) return;
    if (this.beds[kind].url === url && this.beds[kind].source) {
      this.beds[kind].volume = volume;
      return;
    }
    this.unlock();
    if (!this.ctx) return;
    const buffer = await this.load(url);
    if (!buffer) return;
    const out = kind === "bgm" ? this.bgmGain : this.ambientGain;
    if (!out) return;

    this.stopBed(kind, 0.6);
    const source = this.ctx.createBufferSource();
    source.buffer = buffer;
    source.loop = true;
    const gain = this.ctx.createGain();
    const now = this.ctx.currentTime;
    gain.gain.setValueAtTime(0, now);
    gain.gain.linearRampToValueAtTime(volume, now + 0.9);
    source.connect(gain);
    gain.connect(out);
    source.start(now);
    this.beds[kind] = { source, gain, url, volume };
  }

  stopBed(kind: BedName, fade = 0.8) {
    const bed = this.beds[kind];
    if (!bed.source || !this.ctx) return;
    const { source, gain } = bed;
    const now = this.ctx.currentTime;
    try {
      if (gain) {
        gain.gain.cancelScheduledValues(now);
        gain.gain.setValueAtTime(gain.gain.value, now);
        gain.gain.linearRampToValueAtTime(0, now + fade);
      }
      source.stop(now + fade + 0.05);
    } catch {
      /* already stopped */
    }
    this.beds[kind] = { source: null, gain: null, url: "", volume: 0 };
  }

  stopAll() {
    this.stopBed("bgm", 0.5);
    this.stopBed("ambient", 0.5);
  }

  private load(url: string): Promise<AudioBuffer | null> {
    if (!this.ctx) return Promise.resolve(null);
    const cached = this.buffers.get(url);
    if (cached) return Promise.resolve(cached);
    const inflight = this.loading.get(url);
    if (inflight) return inflight;
    const task = (async () => {
      try {
        const res = await fetch(url);
        if (!res.ok) return null;
        const data = await res.arrayBuffer();
        const buffer = await this.ctx!.decodeAudioData(data);
        if (this.buffers.size > 48) {
          this.buffers.clear();
        }
        this.buffers.set(url, buffer);
        return buffer;
      } catch {
        return null;
      } finally {
        this.loading.delete(url);
      }
    })();
    this.loading.set(url, task);
    return task;
  }

  private clamp(value: number): number {
    if (!Number.isFinite(value)) return 0;
    return Math.max(0, Math.min(1, value));
  }
}

export const audio = new AudioEngine();

export function useAudio() {
  return audio;
}

export async function bootAudio(manifest: AudioManifest, volumes: { bgm: number; sfx: number }) {
  audio.configure(manifest, volumes);
  audio.hookUnlock();
}
