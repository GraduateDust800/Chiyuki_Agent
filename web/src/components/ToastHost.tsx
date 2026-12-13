import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { subscribeToast, type ToastType } from '../lib/toast';

interface Item {
  id: number;
  message: string;
  type: ToastType;
  leaving?: boolean;
}

let seq = 0;

function ToastIcon({ type }: { type: ToastType }): ReactNode {
  const common = { width: 15, height: 15, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', strokeWidth: 2.4 } as const;
  if (type === 'error') {
    return (
      <svg {...common}>
        <circle cx="12" cy="12" r="9" />
        <line x1="12" y1="8" x2="12" y2="13" />
        <line x1="12" y1="16.5" x2="12" y2="16.5" />
      </svg>
    );
  }
  if (type === 'success') {
    return (
      <svg {...common}>
        <polyline points="20 6 9 17 4 12" />
      </svg>
    );
  }
  return (
    <svg {...common}>
      <circle cx="12" cy="12" r="9" />
      <line x1="12" y1="11" x2="12" y2="16" />
      <line x1="12" y1="8" x2="12" y2="8" />
    </svg>
  );
}

export function ToastHost(): ReactNode {
  const [items, setItems] = useState<Item[]>([]);

  useEffect(() => {
    return subscribeToast((message, type) => {
      const id = ++seq;
      setItems((prev) => [...prev, { id, message, type }]);
      window.setTimeout(() => {
        setItems((prev) => prev.map((i) => (i.id === id ? { ...i, leaving: true } : i)));
      }, 3000);
      window.setTimeout(() => {
        setItems((prev) => prev.filter((i) => i.id !== id));
      }, 3230);
    });
  }, []);

  return (
    <div className="pointer-events-none fixed inset-x-3 bottom-[max(0.75rem,env(safe-area-inset-bottom))] z-[200] flex flex-col gap-2 sm:inset-x-auto sm:right-5 sm:bottom-5 sm:w-auto">
      {items.map((item) => (
        <div
          key={item.id}
          className={`animate-slide-right pointer-events-auto relative flex w-full max-w-full items-start gap-2.5 sm:w-auto sm:max-w-sm overflow-hidden rounded-2xl border px-4 py-3 text-sm shadow-[var(--overlay-shadow)] backdrop-blur-xl ${
            item.leaving ? 'animate-toast-out' : ''
          } ${
            item.type === 'error'
              ? 'border-danger/40 bg-danger-soft text-danger-soft-foreground'
              : item.type === 'success'
                ? 'border-success/40 bg-success-soft text-success-soft-foreground'
                : 'border-border bg-overlay/90 text-foreground'
          }`}
        >
          <span className="mt-0.5 shrink-0">
            <ToastIcon type={item.type} />
          </span>
          <span className="leading-snug">{item.message}</span>
          <span className="toast-progress absolute inset-x-0 bottom-0 h-0.5 bg-current opacity-30" />
        </div>
      ))}
    </div>
  );
}
