import { reactive } from 'vue'
import { mediaUrl } from './api'

/* ------------------------------------------------------------------ toasts */

export const toasts = reactive([])
let toastSeq = 0

export function toast(message, type = 'info', timeout = 2600) {
  const id = ++toastSeq
  toasts.push({ id, message: String(message || ''), type })
  if (timeout > 0) {
    window.setTimeout(() => {
      const index = toasts.findIndex((item) => item.id === id)
      if (index >= 0) toasts.splice(index, 1)
    }, timeout)
  }
}

export function dismissToast(id) {
  const index = toasts.findIndex((item) => item.id === id)
  if (index >= 0) toasts.splice(index, 1)
}

/* --------------------------------------------------------------- clipboard */

export async function copyText(text) {
  const value = String(text || '')
  if (!value) return false
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(value)
      return true
    }
  } catch (e) {
    /* fall through to the legacy path */
  }
  try {
    const area = document.createElement('textarea')
    area.value = value
    area.setAttribute('readonly', '')
    area.style.position = 'fixed'
    area.style.opacity = '0'
    document.body.appendChild(area)
    area.select()
    const ok = document.execCommand('copy')
    document.body.removeChild(area)
    return ok
  } catch (e) {
    return false
  }
}

/* -------------------------------------------------------------------- time */

const pad = (value) => String(value).padStart(2, '0')

function parseTime(value) {
  if (!value) return null
  if (value instanceof Date) return value
  const text = String(value)
  // Timestamps are stored as naive local ISO strings ("2026-11-29T23:36:01").
  const date = new Date(text)
  return Number.isNaN(date.getTime()) ? null : date
}

export function clockTime(value) {
  const date = parseTime(value)
  if (!date) return ''
  return `${pad(date.getHours())}:${pad(date.getMinutes())}`
}

export function chatTime(value) {
  const date = parseTime(value)
  if (!date) return ''
  const now = new Date()
  const sameDay =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate()
  if (sameDay) return clockTime(date)
  const yesterday = new Date(now)
  yesterday.setDate(now.getDate() - 1)
  if (
    date.getFullYear() === yesterday.getFullYear() &&
    date.getMonth() === yesterday.getMonth() &&
    date.getDate() === yesterday.getDate()
  ) {
    return '昨天'
  }
  if (date.getFullYear() === now.getFullYear()) {
    return `${date.getMonth() + 1}月${date.getDate()}日`
  }
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
}

export function forwardTime(value) {
  if (value === null || value === undefined || value === '') return ''
  const numeric = Number(value)
  if (Number.isFinite(numeric) && numeric > 0) {
    return clockTime(new Date(numeric * 1000))
  }
  return clockTime(value)
}

export function fullTime(value) {
  const date = parseTime(value)
  if (!date) return ''
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(
    date.getDate()
  )} ${clockTime(date)}`
}

/* ------------------------------------------------------------------ media */

const IMAGE_EXT = /\.(png|jpe?g|gif|webp|bmp|apng|avif)$/i
const AUDIO_EXT = /\.(wav|mp3|m4a|aac|ogg|opus|amr|silk|flac)$/i

function sniffDataUrl(payload) {
  if (payload.startsWith('/9j/')) return `data:image/jpeg;base64,${payload}`
  if (payload.startsWith('iVBOR')) return `data:image/png;base64,${payload}`
  if (payload.startsWith('R0lGOD')) return `data:image/gif;base64,${payload}`
  if (payload.startsWith('UklGR')) return `data:image/webp;base64,${payload}`
  if (payload.startsWith('Qk')) return `data:image/bmp;base64,${payload}`
  return `data:image/jpeg;base64,${payload}`
}

/**
 * Turn whatever a segment carries into something an <img>/<audio> can load.
 *
 * ``file`` (a persisted basename) wins; otherwise a full URL, an inline
 * ``base64://`` payload or a bare media file name is resolved.
 */
export function mediaSrc(input) {
  if (!input) return ''
  if (typeof input === 'string') {
    const value = input.trim()
    if (!value) return ''
    if (value.startsWith('base64://')) return sniffDataUrl(value.slice(9))
    if (value.startsWith('data:')) return value
    if (/^https?:\/\//i.test(value)) return value
    if (/^\/api\//.test(value)) return value
    if (/^[^\s/\\]+\.(png|jpe?g|gif|webp|bmp|apng|avif)$/i.test(value)) {
      return mediaUrl(value)
    }
    return ''
  }
  const seg = input
  if (seg.file) return mediaUrl(seg.file)
  return mediaSrc(seg.ref)
}

export function isAudioRef(input) {
  const value = typeof input === 'string' ? input : mediaSrc(input)
  return AUDIO_EXT.test(value.split('?')[0])
}

/* ---------------------------------------------------------------- message */

export function messageId(msg) {
  const qq = String(msg?.qq_id || '').trim()
  if (qq) return qq
  return String(msg?.mid || '').trim()
}

export function shortId(msg) {
  const value = messageId(msg)
  if (!value) return ''
  return value.length > 10 ? value.slice(0, 8) : value
}

export function idTooltip(msg) {
  const lines = []
  if (msg?.qq_id) lines.push(`QQ 消息 ID：${msg.qq_id}`)
  if (msg?.mid) lines.push(`记录 ID：${msg.mid}`)
  return lines.join('\n')
}

/* ------------------------------------------------------------------ misc */

export function initial(name) {
  const value = String(name || '').trim()
  if (!value) return '?'
  // Prefer the first CJK character; otherwise the first two latin letters.
  if (/[\u3400-\u9fff]/.test(value)) return value[0]
  return value.slice(0, 2).toUpperCase()
}

export function hueFor(value) {
  const text = String(value || '')
  let hash = 0
  for (let i = 0; i < text.length; i += 1) {
    hash = (hash * 31 + text.charCodeAt(i)) % 360
  }
  return hash
}

export function isNumericId(value) {
  return /^-?\d+$/.test(String(value || '').trim())
}

export function fileSize(bytes) {
  const size = Number(bytes || 0)
  if (!size) return ''
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`
  return `${(size / 1024 / 1024).toFixed(1)} MB`
}
