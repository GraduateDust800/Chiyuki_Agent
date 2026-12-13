// Thin wrapper around the panel's JSON API. Every call throws a readable
// Error so callers can surface one toast instead of guessing.

async function request(url, options = {}) {
  const response = await fetch(url, {
    headers: { 'Content-Type': 'application/json' },
    cache: 'no-store',
    ...options,
  })
  let data = null
  try {
    data = await response.json()
  } catch (e) {
    data = null
  }
  if (!response.ok) {
    const message =
      (data && (data.error || data.detail)) || `HTTP ${response.status}`
    throw new Error(message)
  }
  if (data && data.success === false) {
    throw new Error(data.error || '请求失败')
  }
  return data || {}
}

const q = (params) => {
  const search = new URLSearchParams()
  Object.entries(params || {}).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') {
      search.set(key, String(value))
    }
  })
  const text = search.toString()
  return text ? `?${text}` : ''
}

export const api = {
  status: () => request('/api/status'),
  chats: () => request('/api/chats'),
  chat: (key) => request(`/api/chat${q({ key })}`),
  deleteChat: (key) =>
    request(`/api/chat${q({ key })}`, { method: 'DELETE' }),
  decisions: (limit = 100) => request(`/api/decisions${q({ limit })}`),
  clearDecisions: () =>
    request('/api/decisions/clear', { method: 'POST', body: '{}' }),
  tools: () => request('/api/tools'),
  setTool: (name, enabled) =>
    request('/api/tools', {
      method: 'POST',
      body: JSON.stringify({ name, enabled }),
    }),
  companion: () => request('/api/companion'),
  saveCompanion: (settings) =>
    request('/api/companion', {
      method: 'POST',
      body: JSON.stringify({ settings }),
    }),
  triggerCompanion: (key, text = '', instruction = '') =>
    request('/api/companion/trigger', {
      method: 'POST',
      body: JSON.stringify({ key, text, instruction }),
    }),
  plugins: () => request('/api/plugins'),
  setPlugin: (name, enabled) =>
    request('/api/plugins', {
      method: 'POST',
      body: JSON.stringify({ name, enabled }),
    }),
}

export const avatarUrl = (kind, id, size = 96) =>
  `/api/avatar${q({ kind, id, size })}`

export const mediaUrl = (name) =>
  `/api/media${q({ name })}`
