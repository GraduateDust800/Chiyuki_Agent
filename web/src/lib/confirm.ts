export interface ConfirmOptions {
  title?: string;
  description?: string;
  confirmLabel?: string;
  cancelLabel?: string;
  danger?: boolean;
}

export interface ConfirmRequest extends ConfirmOptions {
  id: number;
  resolve: (value: boolean) => void;
}

let seq = 0;
let queue: ConfirmRequest[] = [];
const listeners = new Set<() => void>();

function emit() {
  listeners.forEach((l) => l());
}

export function confirmDialog(options: ConfirmOptions = {}): Promise<boolean> {
  return new Promise((resolve) => {
    queue = [...queue, { id: ++seq, ...options, resolve }];
    emit();
  });
}

export function getConfirmQueue(): ConfirmRequest[] {
  return queue;
}

export function settleConfirm(id: number, value: boolean) {
  const target = queue.find((q) => q.id === id);
  if (!target) return;
  queue = queue.filter((q) => q.id !== id);
  target.resolve(value);
  emit();
}

export function subscribeConfirm(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
