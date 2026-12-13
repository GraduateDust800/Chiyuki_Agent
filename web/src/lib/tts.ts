/**
 * Client for the ``tts`` plugin's read-aloud button.
 *
 * The backend exposes plugin methods through the generic WebUI bridge
 * (``/api/plugin-api/<plugin>/<method>``), so this module knows nothing about
 * plugin internals: when the plugin is not loaded the status call simply 404s
 * and every caller hides its UI.
 *
 * Two modes: the old one-shot call (one JSON body with every part), and the
 * streaming one.  The bridge cannot keep a response open, so streaming works
 * like this: ``speak_stream`` starts a worker and returns a token, the page
 * polls ``stream_poll`` for finished parts and queues them for playback while
 * the next part is still being synthesized.
 */

export interface TtsStatus {
  enabled: boolean;
  /** ``llm`` or ``direct`` — already resolved server-side. */
  mode: string;
  language: string;
  /** Replies longer than this get no button (0 = no limit). */
  max_chars: number;
  /** ``true``: part 1 plays before part 2 is synthesized. */
  stream?: boolean;
}

export interface TtsSpeakResult {
  success: boolean;
  urls?: string[];
  url?: string;
  script?: string;
  provider?: string;
  segments?: number;
  error?: string;
}

export interface TtsStreamStart {
  success: boolean;
  token?: string;
  error?: string;
}

export interface TtsStreamItem {
  index?: number;
  url: string;
  provider?: string;
  chars?: number;
}

export interface TtsStreamPoll {
  success: boolean;
  items?: TtsStreamItem[];
  cursor?: number;
  done?: boolean;
  error?: string;
  script?: string;
  segments?: number;
}

const STATUS_TTL = 60_000;

let statusCache: { at: number; value: TtsStatus | null; pending?: Promise<TtsStatus | null> } | null =
  null;

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    ...init,
  });
  const text = await response.text();
  let body: unknown = null;
  try {
    body = text ? JSON.parse(text) : null;
  } catch {
    body = null;
  }
  if (!response.ok) {
    const payload = (body || {}) as { error?: string; detail?: string };
    throw new Error(payload.error || payload.detail || `HTTP ${response.status}`);
  }
  return body as T;
}

/** Cached capability probe: one request per minute at most. */
export async function getTtsStatus(force = false): Promise<TtsStatus | null> {
  const now = Date.now();
  if (!force && statusCache) {
    if (statusCache.pending) return statusCache.pending;
    if (now - statusCache.at < STATUS_TTL) return statusCache.value;
  }
  const pending = (async () => {
    let value: TtsStatus | null = null;
    try {
      const status = await request<TtsStatus>('/api/plugin-api/tts/status');
      value = status && status.enabled ? status : null;
    } catch {
      value = null;
    }
    statusCache = { at: Date.now(), value };
    return value;
  })();
  statusCache = { at: statusCache?.at ?? 0, value: statusCache?.value ?? null, pending };
  return pending;
}

export async function speakText(text: string): Promise<TtsSpeakResult> {
  return request<TtsSpeakResult>('/api/plugin-api/tts/speak', {
    method: 'POST',
    body: JSON.stringify({ text }),
  });
}

/* ------------------------------------------------------------------ streaming */

/** Start a streaming synthesis; the parts are collected with pollSpeechStream. */
export async function startSpeechStream(text: string): Promise<TtsStreamStart> {
  return request<TtsStreamStart>('/api/plugin-api/tts/speak_stream', {
    method: 'POST',
    body: JSON.stringify({ text }),
  });
}

/** Parts finished since ``cursor`` (non-blocking, polled while playing). */
export async function pollSpeechStream(token: string, cursor: number): Promise<TtsStreamPoll> {
  const query = `?token=${encodeURIComponent(token)}&cursor=${encodeURIComponent(String(cursor))}`;
  return request<TtsStreamPoll>(`/api/plugin-api/tts/stream_poll${query}`);
}

/** Stop a session early: the worker drops whatever has not been made yet. */
export async function cancelSpeechStream(token: string): Promise<void> {
  if (!token) return;
  try {
    await request('/api/plugin-api/tts/stream_cancel', {
      method: 'POST',
      body: JSON.stringify({ token }),
    });
  } catch {
    /* expired session (TTL) or unloaded plugin — nothing left to stop */
  }
}

/* ------------------------------------------------------------------ playback */

/** A 30 ms silent WAV (8 kHz, mono, 16-bit): playing it inside the click
 *  handler "unlocks" the element, so the real audio may start later (after
 *  synthesis) without being blocked by the browser's autoplay policy.
 *
 *  This used to be a 44-byte header with zero samples, which Firefox's WAV
 *  demuxer rejects (NS_ERROR_DOM_MEDIA_METADATA_ERR). The failed load left the
 *  element with a MediaError, so the next play() rejected with
 *  "The media resource indicated by the src attribute or assigned media
 *  provider object was not suitable." — that is the error users saw under the
 *  speaker button. A real (if silent) sample makes the unlock work everywhere. */
const SILENT_WAV =
  'data:audio/wav;base64,UklGRgQCAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YeAB' +
  'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA' +
  'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA' +
  'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA' +
  'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA' +
  'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA' +
  'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA' +
  'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA' +
  'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=';

export interface SpeechClient {
  /** Called when playback stops (finished, replaced, or interrupted). */
  reset: () => void;
}

export interface SpeechQueue {
  /** Append a synthesized part; playback starts as soon as one exists. */
  push: (url: string) => void;
  /** No more parts will arrive: stop once the queue drains. */
  close: () => void;
  /** Abort right now (user pressed stop, or the session failed). */
  stop: () => void;
}

const clients = new Set<SpeechClient>();
let activeOwner: SpeechClient | null = null;
let activeAudio: HTMLAudioElement | null = null;
let activeQueue: SpeechQueueImpl | null = null;
let activeSeq = 0;

function detach(audio: HTMLAudioElement): void {
  audio.onended = null;
  audio.onerror = null;
  try {
    audio.pause();
    // ``src = ''`` means "the current document" and makes the browser try to
    // decode the HTML page as media (a noisy MediaError in the console).
    audio.removeAttribute('src');
    audio.load();
  } catch {
    /* an element that never started can throw here */
  }
}

/** Reuse the element unlocked by the click, unless it already failed: a stale
 *  MediaError makes some browsers reject the next play() immediately, and the
 *  fresh element loads fine. */
function playbackElement(element?: HTMLAudioElement): HTMLAudioElement {
  if (element && !element.error) return element;
  return new Audio();
}

/** Whether a value may be handed to an <audio> ``src`` at all.
 *
 *  A missing URL (``undefined``) used to be assigned to ``src``: the browser
 *  resolves that to ``/undefined``, the request 404s, and the media stack only
 *  reports its opaque "the media resource ... was not suitable".  Rejecting
 *  non-URLs here keeps that failure from ever reaching the element. */
function isPlayableSrc(url: unknown): url is string {
  if (typeof url !== 'string') return false;
  const value = url.trim();
  if (!value) return false;
  return (
    value.startsWith('http://') ||
    value.startsWith('https://') ||
    value.startsWith('data:') ||
    value.startsWith('blob:') ||
    value.startsWith('/')
  );
}

/** Tiny label for a URL inside an error message (a ``data:`` URI is huge). */
function shortUrl(url: string): string {
  return url.length > 120 ? `${url.slice(0, 117)}…` : url;
}

/** Turn a play() rejection into something the toast can explain: the media
 *  stack only says "not suitable", so probe the URL once to show whether the
 *  server answered 404, an HTML error page, or nothing at all. */
async function describeFailure(url: string, error: unknown): Promise<Error> {
  const reason = error instanceof Error ? error.message : String(error);
  let detail = '';
  let hint = '';
  try {
    const response = await fetch(url, {
      method: 'GET',
      headers: { Range: 'bytes=0-0' },
      cache: 'no-store',
    });
    const status = response.status;
    const type = (response.headers.get('content-type') || 'unknown type')
      .split(';')[0]
      .trim();
    detail = ` [HTTP ${status}, ${type}]`;
    if (status === 404 || status === 410) {
      // The usual cause: the synthesized file was cleaned up (or the link
      // belongs to an older server run), so a fresh click is all it takes.
      hint = ' — 语音文件已不存在，请重新点击朗读 / audio file gone, click again';
    } else if (type && !type.startsWith('audio/') && !type.startsWith('video/')
      && type !== 'application/octet-stream') {
      hint = ` — 服务器返回的不是音频（${type}）/ not audio`;
    }
  } catch {
    detail = ' [unreachable]';
    hint = ' — 连不上文件服务器 / file server unreachable';
  }
  return new Error(`${reason}${detail}${hint} — ${shortUrl(url)}`);
}

export function stopSpeech(): void {
  activeSeq += 1;
  const queue = activeQueue;
  activeQueue = null;
  activeOwner = null;
  if (queue) queue.stop();
  if (activeAudio) {
    detach(activeAudio);
    activeAudio = null;
  }
  clients.forEach((client) => client.reset());
}

export function registerSpeechClient(client: SpeechClient): () => void {
  clients.add(client);
  return () => {
    clients.delete(client);
    if (activeOwner === client) stopSpeech();
  };
}

/** Start audio inside the user gesture; used only to unlock the element.
 *
 *  The returned element is what the queue plays the synthesized parts on: a
 *  swap of ``src`` after a successful in-gesture play() keeps working without a
 *  fresh user gesture. */
export function unlockAudio(): HTMLAudioElement {
  const audio = new Audio(SILENT_WAV);
  audio.preload = 'auto';
  void audio.play().catch(() => {
    /* blocked (or a browser without WebAudio) — the real play() reports it */
  });
  return audio;
}

/**
 * Playback that starts before the whole reply is synthesized.
 *
 * A plain ``playSpeech`` call needs every URL up front.  With streaming the
 * first part is done long before the last one, so this queue plays whatever
 * it already has and simply waits (without ending) when it runs dry, then
 * resumes as soon as the next part is pushed.
 */
class SpeechQueueImpl implements SpeechQueue {
  private readonly urls: string[] = [];
  private index = 0;
  private playing = false;
  private closed = false;
  private finished = false;
  private readonly seq: number;

  constructor(
    private readonly owner: SpeechClient,
    private readonly element?: HTMLAudioElement,
    private readonly onError?: (error: unknown) => void,
  ) {
    activeSeq += 1;
    this.seq = activeSeq;
    if (activeAudio) {
      detach(activeAudio);
      activeAudio = null;
    }
    activeOwner = owner;
    activeQueue = this;
    clients.forEach((client) => {
      if (client !== owner) client.reset();
    });
  }

  push(url: string): void {
    if (this.finished || !isPlayableSrc(url)) return;
    this.urls.push(url);
    if (!this.playing) this.next();
  }

  close(): void {
    if (this.finished) return;
    this.closed = true;
    if (!this.playing) this.finish();
  }

  stop(): void {
    this.finish();
  }

  private next(): void {
    if (this.finished || this.seq !== activeSeq) return;
    if (this.index >= this.urls.length) {
      // Out of parts: keep the session "playing" so the button still offers
      // stop, and resume the moment a new part lands.
      this.playing = false;
      if (this.closed) this.finish();
      return;
    }
    // Reuse the element unlocked by the click for every chunk: swapping ``src``
    // on it keeps working without a fresh user gesture.
    const audio = playbackElement(this.element);
    const url = this.urls[this.index];
    this.index += 1;
    if (!isPlayableSrc(url)) {
      this.next();
      return;
    }
    this.playing = true;
    activeAudio = audio;
    audio.onended = () => {
      this.playing = false;
      this.next();
    };
    audio.onerror = () => this.finish();
    audio.src = url;
    const started = audio.play();
    if (started && typeof started.catch === 'function') {
      const seq = this.seq;
      started.catch((error: unknown) => {
        this.finish();
        // The browser only says "not suitable"; the extra probe tells the user
        // whether the URL 404'd, answered HTML, or was unreachable.
        void describeFailure(url, error).then((described) => {
          if (seq === activeSeq) this.onError?.(described);
        });
      });
    }
  }

  private finish(): void {
    if (this.finished) return;
    this.finished = true;
    if (activeQueue === this) activeQueue = null;
    if (activeAudio) {
      detach(activeAudio);
      activeAudio = null;
    }
    if (activeOwner === this.owner) activeOwner = null;
    this.owner.reset();
  }
}

export function createSpeechQueue(
  owner: SpeechClient,
  element?: HTMLAudioElement,
  onError?: (error: unknown) => void,
): SpeechQueue {
  return new SpeechQueueImpl(owner, element, onError);
}

export function playSpeech(
  owner: SpeechClient,
  urls: string[],
  element?: HTMLAudioElement,
  onError?: (error: unknown) => void,
): void {
  activeSeq += 1;
  const seq = activeSeq;
  const oldQueue = activeQueue;
  activeQueue = null;
  if (oldQueue) oldQueue.stop();
  if (activeAudio) {
    detach(activeAudio);
    activeAudio = null;
  }
  activeOwner = owner;
  clients.forEach((client) => {
    if (client !== owner) client.reset();
  });

  let index = 0;
  const finish = () => {
    if (seq !== activeSeq) return;
    activeOwner = null;
    activeAudio = null;
    owner.reset();
  };
  const step = () => {
    if (seq !== activeSeq) return;
    if (index >= urls.length) {
      finish();
      return;
    }
    // Take the URL at the current cursor, then advance: reading ``urls[index - 1]``
    // handed ``undefined`` to the very first play(), which the browser resolves
    // to a relative /undefined and rejects with MEDIA_ERR_SRC_NOT_SUPPORTED
    // ("The media resource indicated by the src attribute ... was not suitable").
    const url = urls[index];
    index += 1;
    if (!isPlayableSrc(url)) {
      step();
      return;
    }
    const audio = playbackElement(element);
    activeAudio = audio;
    audio.onended = step;
    audio.onerror = finish;
    audio.src = url;
    const started = audio.play();
    if (started && typeof started.catch === 'function') {
      started.catch((error: unknown) => {
        if (seq !== activeSeq) return;
        finish();
        void describeFailure(url, error).then((described) => {
          if (seq === activeSeq) onError?.(described);
        });
      });
    }
  };
  step();
}
