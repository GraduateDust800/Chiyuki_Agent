import { useEffect, useRef, useState, type ReactNode } from 'react';
import { t } from '../../lib/i18n';
import { showToast } from '../../lib/toast';
import {
  cancelSpeechStream,
  createSpeechQueue,
  getTtsStatus,
  playSpeech,
  pollSpeechStream,
  registerSpeechClient,
  speakText,
  startSpeechStream,
  stopSpeech,
  unlockAudio,
  type SpeechClient,
  type SpeechQueue,
  type TtsStatus,
} from '../../lib/tts';

const SPEAKER_ICON = (
  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
    <polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5" />
    <path d="M15.54 8.46a5 5 0 010 7.07" />
    <path d="M19.07 4.93a10 10 0 010 14.14" />
  </svg>
);

const STOP_ICON = (
  <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor">
    <rect x="6" y="6" width="12" height="12" rx="2" />
  </svg>
);

const SPINNER = (
  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" className="animate-spin">
    <path d="M12 3a9 9 0 019 9" />
  </svg>
);

/** How often the page asks for parts that finished while the previous one plays. */
const POLL_INTERVAL = 150;

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/**
 * Speaker under an assistant bubble. Renders nothing at all unless the ``tts``
 * plugin is loaded and its WebUI button is enabled, so disabling the plugin or
 * turning the feature off changes nothing else in the chat.
 */
export function SpeakButton({ text }: { text: string }): ReactNode {
  const [status, setStatus] = useState<TtsStatus | null>(null);
  const [phase, setPhase] = useState<'idle' | 'loading' | 'playing'>('idle');
  const requestRef = useRef(0);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const streamRef = useRef<{ token: string; cancelled: boolean } | null>(null);
  const clientRef = useRef<SpeechClient | null>(null);
  if (!clientRef.current) {
    clientRef.current = {
      reset: () => {
        // Also abandons an in-flight session: the worker stops making parts
        // that would never be heard.
        requestRef.current += 1;
        const session = streamRef.current;
        streamRef.current = null;
        if (session && !session.cancelled) {
          session.cancelled = true;
          void cancelSpeechStream(session.token);
        }
        setPhase('idle');
      },
    };
  }

  useEffect(() => {
    let alive = true;
    void getTtsStatus().then((value) => {
      if (alive) setStatus(value);
    });
    const unregister = registerSpeechClient(clientRef.current as SpeechClient);
    return () => {
      alive = false;
      unregister();
    };
  }, []);

  const report = (error: unknown) => {
    showToast(
      t('speak_failed', 'Speech synthesis failed: {error}').replace('{error}', messageOf(error)),
      'error',
    );
  };

  /**
   * Streaming path: start a session, then play each part as it lands while the
   * next one is still being synthesized. Returns once the last part is queued.
   */
  const speakStreaming = async (value: string, request: number, client: SpeechClient) => {
    const started = await startSpeechStream(value);
    if (request !== requestRef.current) {
      if (started.token) void cancelSpeechStream(started.token);
      return;
    }
    if (!started.success || !started.token) {
      throw new Error(started.error || t('speak_failed', 'Speech synthesis failed'));
    }
    const session = { token: started.token, cancelled: false };
    streamRef.current = session;
    let queue: SpeechQueue | null = null;
    try {
      let cursor = 0;
      for (;;) {
        const poll = await pollSpeechStream(session.token, cursor);
        if (session.cancelled || request !== requestRef.current) return;
        if (!poll.success) {
          throw new Error(poll.error || t('speak_failed', 'Speech synthesis failed'));
        }
        cursor = poll.cursor ?? cursor;
        for (const item of poll.items ?? []) {
          if (!item.url) continue;
          if (!queue) {
            // Created lazily so the click-time unlocked element is used and
            // playback starts with the very first part.
            queue = createSpeechQueue(client, audioRef.current ?? undefined, report);
            audioRef.current = null;
            setPhase('playing');
          }
          queue.push(item.url);
        }
        if (poll.done) {
          if (!queue) {
            throw new Error(poll.error || t('speak_failed', 'Speech synthesis failed'));
          }
          if (poll.error) report(new Error(poll.error));
          queue.close();
          return;
        }
        await sleep(POLL_INTERVAL);
      }
    } catch (error) {
      if (queue) queue.stop();
      throw error;
    }
  };

  const trimmed = text.trim();
  if (!status || !status.enabled || !trimmed) return null;
  if (status.max_chars > 0 && trimmed.length > status.max_chars) return null;

  const handleClick = () => {
    const client = clientRef.current as SpeechClient;
    if (phase === 'playing') {
      stopSpeech();
      return;
    }
    if (phase === 'loading') return;
    // Unlock the element while we still are inside the click gesture: a
    // synthesis can easily take a few seconds and the browser would otherwise
    // refuse to start the audio afterwards.
    audioRef.current = unlockAudio();
    const request = requestRef.current + 1;
    requestRef.current = request;
    setPhase('loading');
    void (async () => {
      try {
        if (status.stream) {
          await speakStreaming(trimmed, request, client);
          return;
        }
        const result = await speakText(trimmed);
        if (request !== requestRef.current) return;
        if (!result.success || !result.urls || result.urls.length === 0) {
          throw new Error(result.error || t('speak_failed', 'Speech synthesis failed'));
        }
        playSpeech(client, result.urls, audioRef.current ?? undefined, report);
        audioRef.current = null;
        setPhase('playing');
      } catch (error) {
        if (request !== requestRef.current) return;
        audioRef.current = null;
        streamRef.current = null;
        setPhase('idle');
        report(error);
      }
    })();
  };

  const title =
    phase === 'playing'
      ? t('speak_stop', 'Stop')
      : phase === 'loading'
        ? t('speak_loading', 'Synthesizing…')
        : t('speak_aloud', 'Read aloud');

  return (
    <button
      type="button"
      title={title}
      aria-label={title}
      aria-busy={phase === 'loading'}
      onClick={handleClick}
      className={`flex h-8 w-8 items-center justify-center rounded-lg transition hover:bg-surface-hover md:h-7 md:w-7 ${
        phase === 'idle' ? 'text-muted hover:text-foreground' : 'text-accent'
      }`}
    >
      {phase === 'loading' ? SPINNER : phase === 'playing' ? STOP_ICON : SPEAKER_ICON}
    </button>
  );
}
