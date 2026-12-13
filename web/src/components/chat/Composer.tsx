import { useEffect, useRef, useState, type ChangeEvent, type ClipboardEvent, type DragEvent, type KeyboardEvent, type ReactNode } from 'react';
import { Button, Kbd, Spinner } from '@heroui/react';
import { useApp } from '../../store/AppContext';
import { t } from '../../lib/i18n';
import { showToast } from '../../lib/toast';
import { attachmentOf } from '../../lib/files';
import { useIsMobile, useTouchOnly } from '../../lib/responsive';
import type { AttachmentRecord } from '../../types';
import { FileCard } from './FileCard';
import { ModeSelector } from './ModeSelector';
import { ModelSelector } from './ModelSelector';

const MAX_ATTACHMENTS = 10;

const MIME_EXT: Record<string, string> = {
  'image/png': 'png',
  'image/jpeg': 'jpg',
  'image/gif': 'gif',
  'image/webp': 'webp',
  'image/bmp': 'bmp',
  'image/avif': 'avif',
  'image/svg+xml': 'svg',
};

function timestamp(): string {
  return new Date().toISOString().replace(/[-:.TZ]/g, '').slice(0, 14);
}

function filesFromClipboard(dt: DataTransfer | null): File[] {
  if (!dt) return [];
  const seen = new Set<File>();
  const out: File[] = [];
  const push = (f: File | null) => {
    if (f && !seen.has(f)) {
      seen.add(f);
      out.push(f);
    }
  };
  for (const item of Array.from(dt.items || [])) {
    if (item.kind === 'file') push(item.getAsFile());
  }
  for (const f of Array.from(dt.files || [])) push(f);
  return out;
}

function withClipboardName(file: File): File {
  const name = (file.name || '').trim();
  const isImage = file.type.indexOf('image/') === 0;
  if (name && !(isImage && name === 'image.png')) return file;
  if (!isImage) return file;
  const ext = MIME_EXT[file.type.split(';')[0].trim().toLowerCase()] || 'png';
  return new File([file], `pasted-${timestamp()}.${ext}`, { type: file.type || 'image/png' });
}

function uploadFiles(files: File[], onProgress: (p: number) => void): Promise<{
  text?: string;
  images?: string[];
  attachments?: AttachmentRecord[];
  skipped?: string[];
}> {
  return new Promise((resolve, reject) => {
    const fd = new FormData();
    files.forEach((f) => fd.append('files', f));
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/attachments');
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable && e.total) onProgress(e.loaded / e.total);
    };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          resolve(JSON.parse(xhr.responseText));
        } catch (err) {
          reject(err);
        }
      } else {
        reject(new Error('HTTP ' + xhr.status));
      }
    };
    xhr.onerror = () => reject(new Error('upload failed'));
    xhr.send(fd);
  });
}

export function Composer(): ReactNode {
  const {
    currentSessionId,
    processing,
    sendTurn,
    queueTurn,
    abortTurn,
    stopTurn,
    queuedMessages,
    queueLimit,
    dequeueMessage,
    composerDraft,
    setComposerDraft,
    streaming,
    setStream,
    sessions,
    modes,
    defaultModeId,
  } = useApp();
  const isMobile = useIsMobile();
  const touchOnly = useTouchOnly();
  // A soft keyboard's Enter key is the newline key, so this is what the input
  // behaviour keys off — not the width alone (desktop-site mode on a phone is
  // wide but still has no physical keyboard).
  const enterInsertsNewline = isMobile || touchOnly;
  const [text, setText] = useState('');
  const [files, setFiles] = useState<File[]>([]);
  const [uploading, setUploading] = useState(false);
  const [progress, setProgress] = useState(0);
  const [dragOver, setDragOver] = useState(false);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const autoGrow = () => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = Math.min(el.scrollHeight, 160) + 'px';
  };

  useEffect(() => {
    if (!composerDraft) return;
    setText(composerDraft);
    setComposerDraft('');
    requestAnimationFrame(() => {
      autoGrow();
      inputRef.current?.focus();
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [composerDraft]);

  const addFiles = (list: FileList | File[]) => {
    const incoming = Array.from(list || []);
    setFiles((prev) => {
      const next = [...prev];
      for (const f of incoming) {
        if (next.length >= MAX_ATTACHMENTS) {
          showToast(t('attach_limit', 'Up to 10 files'), 'error');
          break;
        }
        next.push(f);
      }
      return next;
    });
  };

  const handleSend = async () => {
    if (!currentSessionId) return;
    // ``/stop`` is a control action, not a prompt: it never opens user/assistant
    // bubbles (``sendTurn`` would, and the server would never fill them).
    if (!files.length && text.trim() === '/stop') {
      setText('');
      requestAnimationFrame(autoGrow);
      stopTurn();
      return;
    }
    const trimmed = text.trim();
    if (!trimmed && !files.length) return;
    // While a turn runs the composer keeps working: the message is parked in
    // the server-side queue and sent automatically when the turn ends. Refuse
    // locally once the queue is full so the limit is obvious before typing.
    if (processing && queuedMessages.length >= queueLimit) {
      showToast(
        t('queue_full', '排队已满（最多 {max} 条），这条消息没有加入。').replace('{max}', String(queueLimit)),
        'error',
      );
      return;
    }

    let outgoing = trimmed;
    let images: string[] = [];
    let sentAttachments: AttachmentRecord[] = [];
    let displayText = trimmed;

    if (files.length) {
      setUploading(true);
      setProgress(0);
      try {
        const data = await uploadFiles(files, setProgress);
        if (data.text) outgoing = (trimmed ? trimmed + '\n\n' : '') + data.text;
        images = data.images || [];
        sentAttachments = Array.isArray(data.attachments) ? data.attachments : files.map(attachmentOf);
        if (data.skipped && data.skipped.length) {
          showToast(`${t('attach_skipped', 'Skipped unsupported files')}: ${data.skipped.join(', ')}`, 'error');
        }
      } catch (e) {
        showToast(String(e), 'error');
        sentAttachments = files.map(attachmentOf);
        displayText = (trimmed ? trimmed + '\n' : '') + '📎 ' + files.map((f) => f.name).join(', ');
      } finally {
        setUploading(false);
        setProgress(0);
      }
    }

    if (files.length && !outgoing.trim()) {
      showToast(t('attach_failed', 'File upload failed, please retry'), 'error');
      return;
    }

    setFiles([]);
    if (fileRef.current) fileRef.current.value = '';
    setText('');
    requestAnimationFrame(autoGrow);

    const payload = { message: outgoing, display: displayText, attachments: sentAttachments, images };
    if (processing) queueTurn(payload);
    else sendTurn(payload);
  };

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    // Enter also confirms candidates in a Chinese/Japanese IME; that keypress
    // belongs to the input method, not to us.
    if (e.nativeEvent.isComposing) return;
    if (e.key !== 'Enter' || e.shiftKey) return;
    // Phone / touch layouts: Enter inserts a newline and sending is the send
    // button's job, so a long message can be composed without accidentally
    // firing it half-finished.
    if (enterInsertsNewline) return;
    e.preventDefault();
    handleSend();
  };

  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    setDragOver(false);
    if (e.dataTransfer?.files) addFiles(e.dataTransfer.files);
  };

  const onPaste = (e: ClipboardEvent) => {
    const pasted = filesFromClipboard(e.clipboardData);
    if (!pasted.length) return;
    e.preventDefault();
    addFiles(pasted.map(withClipboardName));
  };

  const disabled = (!text.trim() && !files.length) || !currentSessionId;

  const currentModeId = (currentSessionId
    ? sessions.find((s) => s.id === currentSessionId)?.mode
    : undefined) || defaultModeId || 'build';
  const currentMode = modes.find((mode) => mode.id === currentModeId) || null;
  // Chat modes (daily / companion) mark themselves as non-streaming so the
  // finished reply can be segmented and decorated with stickers.
  const chatMode = currentMode?.streaming === false;

  const toggleStreaming = () => {
    const next = !streaming;
    setStream(next);
    if (next && chatMode) {
      showToast(
        t(
          'streaming_chat_warning_short',
          '已开启流式传输：分段和表情相关的钩子可能失效。',
        ),
        'info',
      );
    }
  };

  return (
    <div className="composer-dock border-t border-separator/70 bg-surface/70 backdrop-blur-xl">
      <div className="composer-shell mx-auto w-full max-w-3xl">
        {queuedMessages.length > 0 && (
          <div className="mb-2 rounded-2xl border border-border/70 bg-surface/70 px-3 py-2">
            <div className="mb-1 flex items-center justify-between gap-2 text-[11px] text-muted">
              <span className="font-medium">
                {t('queue_title', '排队中')} · {queuedMessages.length}/{queueLimit}
              </span>
              <span className="truncate">{t('queue_hint', '打断当前回复，工具跑完后立即发送')}</span>
            </div>
            <ul className="flex flex-col gap-1">
              {queuedMessages.map((item, index) => (
                <li key={item.id} className="group flex items-start gap-2 text-xs">
                  <span className="mt-0.5 shrink-0 text-muted">{index + 1}.</span>
                  <span className="max-h-10 min-w-0 flex-1 overflow-hidden whitespace-pre-wrap break-words">
                    {item.text || `📎 ${item.attachments.map((a) => a.name).join(', ')}`}
                  </span>
                  <button
                    type="button"
                    className="shrink-0 rounded px-1 leading-5 text-muted transition hover:text-danger"
                    aria-label={t('queue_remove', '移除这条排队消息')}
                    title={t('queue_remove', '移除这条排队消息')}
                    onClick={() => dequeueMessage(item.id)}
                  >
                    ×
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}
        {files.length > 0 && (
          <div className="mb-2 flex flex-wrap gap-2">
            {files.map((f, i) => (
              <FileCard
                key={`${f.name}-${i}`}
                att={attachmentOf(f)}
                progress={uploading ? progress : undefined}
                onRemove={() => setFiles((prev) => prev.filter((_, idx) => idx !== i))}
              />
            ))}
          </div>
        )}

        <div
          className={`flex items-end gap-2 rounded-3xl border bg-field p-2 shadow-sm transition-all ${
            dragOver
              ? 'drag-active border-accent ring-2 ring-accent/30'
              : 'border-border focus-within:border-accent/60 focus-within:shadow-lg focus-within:shadow-accent/10'
          }`}
          onDragOver={(e) => {
            e.preventDefault();
            setDragOver(true);
          }}
          onDragLeave={() => setDragOver(false)}
          onDrop={onDrop}
          onPaste={onPaste}
        >
          <input
            ref={fileRef}
            type="file"
            multiple
            className="hidden"
            onChange={(e: ChangeEvent<HTMLInputElement>) => {
              if (e.target.files) addFiles(e.target.files);
              e.target.value = '';
            }}
          />
          <Button
            isIconOnly
            variant="ghost"
            aria-label={t('btn_attach_title', 'Attach files')}
            isDisabled={uploading}
            onPress={() => fileRef.current?.click()}
          >
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M21.44 11.05l-9.19 9.19a6 6 0 01-8.49-8.49l9.19-9.19a4 4 0 015.66 5.66l-9.2 9.19a2 2 0 01-2.83-2.83l8.49-8.48" />
            </svg>
          </Button>

          <textarea
            ref={inputRef}
            className="max-h-40 min-h-[24px] flex-1 resize-none bg-transparent py-1.5 text-sm outline-none placeholder:text-field-placeholder"
            rows={1}
            enterKeyHint={enterInsertsNewline ? 'enter' : 'send'}
            value={text}
            placeholder={processing
              ? t('queue_placeholder', '生成中…继续输入会打断当前回复（最多 {max} 条）')
                  .replace('{max}', String(queueLimit))
              : enterInsertsNewline
                ? t('placeholder_input_mobile', '输入消息…（回车换行，点按钮发送）')
                : t('placeholder_input', 'Type your message... (Enter to send, Shift+Enter for newline)')}
            onChange={(e) => {
              setText(e.target.value);
              autoGrow();
            }}
            onKeyDown={onKeyDown}
          />

          <Button
            isIconOnly
            variant={streaming ? 'primary' : 'ghost'}
            aria-label={`${streaming
              ? t('streaming_disable', '关闭流式传输')
              : t('streaming_enable', '开启流式传输')}${streaming && chatMode
              ? t('streaming_chat_warning_short', ' · 分段和表情相关的钩子可能失效')
              : ''}`}
            isDisabled={!currentSessionId}
            onPress={toggleStreaming}
          >
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              {streaming ? (
                <>
                  <path d="M3 12h4l2.5-7 5 14L17 12h4" />
                  <path d="M3 19h18" opacity="0.35" />
                </>
              ) : (
                <>
                  <path d="M3 12h4l2.5-7 5 14L17 12h4" opacity="0.45" />
                  <path d="M4 4l16 16" />
                </>
              )}
            </svg>
          </Button>

          {processing && (
            <Button
              isIconOnly
              variant="danger"
              aria-label={t('btn_stop_title', 'Stop')}
              onPress={abortTurn}
            >
              <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor">
                <rect x="6" y="6" width="12" height="12" rx="2" />
              </svg>
            </Button>
          )}
          <Button
            isIconOnly
            className="send-btn"
            variant={disabled ? 'ghost' : 'primary'}
            aria-label={processing ? t('btn_queue_title', 'Queue message') : t('btn_send_title', 'Send message')}
            isDisabled={disabled}
            onPress={handleSend}
          >
            {uploading ? (
              <Spinner color="current" size="sm" />
            ) : (
              <span className="send-icon inline-flex">
                <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                  <line x1="22" y1="2" x2="11" y2="13" />
                  <polygon points="22 2 15 22 11 13 2 9 22 2" />
                </svg>
              </span>
            )}
          </Button>
        </div>

        {streaming && chatMode && (
          <div className="mt-1.5 flex items-start gap-1.5 rounded-xl border border-warning/30 bg-warning/10 px-2.5 py-1.5 text-[11px] leading-snug text-warning">
            <span aria-hidden="true">⚠️</span>
            <span>
              {t(
                'streaming_chat_warning',
                '流式传输已开启：分段和表情相关的钩子可能失效，回复可能无法正确拆分为多条气泡或显示表情。',
              )}
            </span>
          </div>
        )}

        <div className="mt-1.5 flex items-center justify-between gap-2 px-2 text-[11px] text-muted">
          <div className="flex min-w-0 items-center gap-1.5">
            <ModelSelector />
            <ModeSelector />
          </div>
          <div
            className={`composer-hint items-center gap-1.5 ${isMobile ? 'flex' : 'hidden sm:flex'}`}
            aria-hidden="true"
          >
            {enterInsertsNewline ? (
              <>
                <Kbd>↵</Kbd>
                <span>{t('composer_hint_newline_mobile', '换行')}</span>
                <span className="opacity-40">·</span>
                <span>{t('composer_hint_tap_send', '点按钮发送')}</span>
              </>
            ) : (
              <>
                <Kbd>Enter</Kbd>
                <span>{t('composer_hint_send', 'send')}</span>
                <span className="opacity-40">·</span>
                <Kbd>Shift</Kbd>
                <span>+</span>
                <Kbd>Enter</Kbd>
                <span>{t('composer_hint_newline', 'newline')}</span>
              </>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
