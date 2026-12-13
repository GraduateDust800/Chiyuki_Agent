/**
 * Keeps ``--app-height`` in sync with the *visual* viewport.
 *
 * ``100dvh`` alone is not enough on iOS: when the soft keyboard opens the
 * layout viewport keeps its size while the visual viewport shrinks, so the
 * composer ends up hidden behind the keyboard. Mirroring the visual viewport
 * into a CSS variable lets ``#root`` follow the keyboard in both directions.
 */
export function installViewportHeight(): () => void {
  const root = document.documentElement;
  const vv = window.visualViewport;
  let frame = 0;

  const apply = () => {
    frame = 0;
    const height = vv?.height ?? window.innerHeight;
    if (height > 0) root.style.setProperty('--app-height', `${Math.round(height)}px`);
  };

  const schedule = () => {
    if (frame) return;
    frame = window.requestAnimationFrame(apply);
  };

  apply();
  window.addEventListener('resize', schedule);
  window.addEventListener('orientationchange', schedule);
  vv?.addEventListener('resize', schedule);

  return () => {
    if (frame) window.cancelAnimationFrame(frame);
    window.removeEventListener('resize', schedule);
    window.removeEventListener('orientationchange', schedule);
    vv?.removeEventListener('resize', schedule);
    root.style.removeProperty('--app-height');
  };
}
