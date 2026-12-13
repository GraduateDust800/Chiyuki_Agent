export type ToastType = 'info' | 'success' | 'error';

type Listener = (message: string, type: ToastType) => void;

const listeners = new Set<Listener>();

export function showToast(message: string, type: ToastType = 'info') {
  listeners.forEach((l) => l(message, type));
}

export function subscribeToast(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
