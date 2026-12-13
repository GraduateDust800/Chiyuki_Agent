import { useEffect, useRef, type ReactNode } from 'react';
import { createPortal } from 'react-dom';

interface MobileDrawerProps {
  open: boolean;
  onClose: () => void;
  /** Accessible name for the dialog. */
  label: string;
  children: ReactNode;
}

/**
 * Off-canvas panel used by both the chat sidebar and the admin nav below the
 * ``md`` breakpoint.
 *
 * Deliberately hand-rolled instead of HeroUI's ``Drawer``: the built-in one
 * sets ``touch-action: none`` on the dialog for drag-to-dismiss, which stops the
 * nested session list from panning on touch devices. This version only needs
 * the backdrop, the slide transition and Escape, and keeps scrolling intact.
 */
export function MobileDrawer({ open, onClose, label, children }: MobileDrawerProps): ReactNode {
  // Keep the latest callback without re-subscribing: the app re-renders often,
  // and re-subscribing mid-keypress would drop the listener that is about to
  // run (the shell also listens for Escape to close the thinking panel).
  const closeRef = useRef(onClose);
  useEffect(() => {
    closeRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        closeRef.current();
      }
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [open]);

  return createPortal(
    <div className={`fixed inset-0 z-[150] ${open ? '' : 'pointer-events-none'}`} inert={!open}>
      <div
        className={`absolute inset-0 bg-black/45 backdrop-blur-[2px] transition-opacity duration-200 ${
          open ? 'opacity-100' : 'opacity-0'
        }`}
        onClick={onClose}
      />
      <div
        role="dialog"
        aria-modal="true"
        aria-label={label}
        className={`absolute inset-y-0 left-0 flex max-w-[86vw] bg-surface shadow-[var(--overlay-shadow)] transition-transform duration-300 ease-[cubic-bezier(0.32,0.72,0,1)] ${
          open ? 'translate-x-0' : '-translate-x-full'
        }`}
      >
        {children}
      </div>
    </div>,
    document.body,
  );
}
