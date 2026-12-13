function readToken() {
  try {
    return new URLSearchParams(window.location.search).get('token') || '';
  } catch {
    return '';
  }
}

export async function fetchFiles() {
  const token = readToken();
  const endpoint = token
    ? `/api/files?token=${encodeURIComponent(token)}`
    : '/api/files';
  const response = await fetch(endpoint, {
    headers: { Accept: 'application/json' },
    cache: 'no-store',
  });
  if (response.status === 403) {
    throw new Error('访问令牌无效或缺失，请在页面地址后加上 ?token=...');
  }
  if (!response.ok) {
    throw new Error(`文件服务返回 HTTP ${response.status}`);
  }
  const data = await response.json();
  const files = Array.isArray(data.files) ? data.files : [];
  const stats = data.stats && typeof data.stats === 'object' ? data.stats : {};
  return {
    files: files.map((file) => ({
      name: String(file.name || ''),
      url: String(file.url || ''),
      size: Number(file.size) || 0,
      mtime: Number(file.mtime) || 0,
      mime: String(file.mime || ''),
      kind: file.kind === 'image' ? 'image' : 'file',
      ext: String(file.ext || ''),
    })),
    stats: {
      count: Number(stats.count) || 0,
      images: Number(stats.images) || 0,
      total_size: Number(stats.total_size) || 0,
      latest_mtime: stats.latest_mtime ? Number(stats.latest_mtime) : null,
    },
  };
}
