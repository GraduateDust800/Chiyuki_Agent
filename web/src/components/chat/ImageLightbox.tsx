import { useEffect, useCallback, useState, useRef, type ReactNode } from 'react';

interface ImageLightboxProps {
  open: boolean;
  src: string;
  alt?: string;
  onClose: () => void;
}

export function ImageLightbox({ open, src, alt, onClose }: ImageLightboxProps): ReactNode | null {
  const [mounted, setMounted] = useState(open);
  const [scale, setScale] = useState(1);
  const [pos, setPos] = useState({ x: 0, y: 0 });
  const [rotation, setRotation] = useState(0);
  const [isDragging, setIsDragging] = useState(false);
  const dragStartRef = useRef({ x: 0, y: 0, px: 0, py: 0 });

  // Reset state whenever a new image opens
  useEffect(() => {
    if (open) {
      setMounted(true);
      setScale(1);
      setPos({ x: 0, y: 0 });
      setRotation(0);
      setIsDragging(false);
    }
  }, [open]);

  const handleClose = useCallback(() => {
    if (!mounted) return;
    setMounted(false);
    setTimeout(() => onClose(), 220);
  }, [mounted, onClose]);

  useEffect(() => {
    if (!mounted) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') handleClose();
    };
    document.addEventListener('keydown', handleKeyDown);
    const originalOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => {
      document.removeEventListener('keydown', handleKeyDown);
      document.body.style.overflow = originalOverflow;
    };
  }, [mounted, handleClose]);

  const zoomIn = useCallback(() => setScale((s) => Math.min(s * 1.25, 10)), []);
  const zoomOut = useCallback(() => setScale((s) => Math.max(s / 1.25, 0.2)), []);
  const reset = useCallback(() => {
    setScale(1);
    setPos({ x: 0, y: 0 });
    setRotation(0);
  }, []);
  const rotateLeft = useCallback(() => setRotation((r) => (r - 90) % 360), []);
  const rotateRight = useCallback(() => setRotation((r) => (r + 90) % 360), []);

  const handleWheel = useCallback((e: React.WheelEvent) => {
    e.preventDefault();
    e.stopPropagation();
    if (e.deltaY < 0) {
      setScale((s) => Math.min(s * 1.15, 10));
    } else {
      setScale((s) => Math.max(s / 1.15, 0.2));
    }
  }, []);

  const handleMouseDown = useCallback((e: React.MouseEvent) => {
    // Allow dragging even at scale 1 so rotated images can be repositioned
    if (e.button !== 0) return;
    setIsDragging(true);
    dragStartRef.current = { x: e.clientX, y: e.clientY, px: pos.x, py: pos.y };
  }, [pos]);

  const handleMouseMove = useCallback((e: React.MouseEvent) => {
    if (!isDragging) return;
    const dx = e.clientX - dragStartRef.current.x;
    const dy = e.clientY - dragStartRef.current.y;
    setPos({ x: dragStartRef.current.px + dx, y: dragStartRef.current.py + dy });
  }, [isDragging]);

  const handleMouseUp = useCallback(() => {
    setIsDragging(false);
  }, []);

  const handleDoubleClick = useCallback(() => {
    if (scale !== 1 || pos.x !== 0 || pos.y !== 0 || rotation !== 0) {
      reset();
    } else {
      setScale(2);
    }
  }, [scale, pos, rotation, reset]);

  const handleDownload = useCallback(async () => {
    try {
      const response = await fetch(src);
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = alt || 'image';
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
    } catch {
      window.open(src, '_blank');
    }
  }, [src, alt]);

  if (!mounted) return null;
  const closing = !open;

  const transform = `translate(${pos.x}px, ${pos.y}px) scale(${scale}) rotate(${rotation}deg)`;
  const canDrag = scale > 1 || rotation % 360 !== 0;

  return (
    <div
      className={`image-lightbox ${closing ? 'closing' : ''} ${isDragging ? 'dragging' : ''}`}
      onClick={(event) => {
        if (event.target === event.currentTarget) handleClose();
      }}
      onWheel={handleWheel}
      onMouseMove={handleMouseMove}
      onMouseUp={handleMouseUp}
      onMouseLeave={handleMouseUp}
      role="dialog"
      aria-modal="true"
      aria-label="图片预览"
    >
      <img
        src={src}
        alt={alt || ''}
        className={`image-lightbox-img ${closing ? 'closing' : ''}`}
        style={{ transform, cursor: canDrag ? (isDragging ? 'grabbing' : 'grab') : 'default' }}
        onMouseDown={handleMouseDown}
        onDoubleClick={handleDoubleClick}
        draggable={false}
      />
      <button
        type="button"
        className="image-lightbox-close"
        onClick={handleClose}
        aria-label="关闭"
        title="关闭 (Esc)"
      >
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
          <line x1="18" y1="6" x2="6" y2="18" />
          <line x1="6" y1="6" x2="18" y2="18" />
        </svg>
      </button>

      {/* Toolbar */}
      <div className="image-lightbox-toolbar" onClick={(e) => e.stopPropagation()}>
        <button type="button" onClick={zoomOut} title="缩小 (-)" aria-label="缩小">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <line x1="5" y1="12" x2="19" y2="12" />
          </svg>
        </button>
        <span className="image-lightbox-zoom-level">{Math.round(scale * 100)}%</span>
        <button type="button" onClick={zoomIn} title="放大 (+)" aria-label="放大">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <line x1="12" y1="5" x2="12" y2="19" />
            <line x1="5" y1="12" x2="19" y2="12" />
          </svg>
        </button>
        <div className="image-lightbox-toolbar-divider" />
        <button type="button" onClick={rotateLeft} title="向左旋转" aria-label="向左旋转">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <polyline points="9 14 4 9 9 4" />
            <path d="M4 9h10a6 6 0 0 1 6 6v0" />
          </svg>
        </button>
        <button type="button" onClick={rotateRight} title="向右旋转" aria-label="向右旋转">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <polyline points="15 14 20 9 15 4" />
            <path d="M20 9H10a6 6 0 0 0-6 6v0" />
          </svg>
        </button>
        <div className="image-lightbox-toolbar-divider" />
        <button type="button" onClick={reset} title="适应窗口 (双击图片)" aria-label="适应窗口">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <path d="M8 3H5a2 2 0 0 0-2 2v3m18 0V5a2 2 0 0 0-2-2h-3m0 18h3a2 2 0 0 0 2-2v-3M3 16v3a2 2 0 0 0 2 2h3" />
          </svg>
        </button>
        <button type="button" onClick={handleDownload} title="下载图片" aria-label="下载图片">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
            <polyline points="7 10 12 15 17 10" />
            <line x1="12" y1="15" x2="12" y2="3" />
          </svg>
        </button>
      </div>
    </div>
  );
}
