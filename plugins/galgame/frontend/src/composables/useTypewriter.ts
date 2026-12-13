import { onBeforeUnmount, ref } from "vue";

/**
 * Character-by-character reveal driven by rAF.
 *
 * ``cps`` is characters per second (0 = instant). ``finish()`` jumps to the
 * end, which is what a click on the dialogue box does before it advances.
 */
export function useTypewriter() {
  const shown = ref("");
  const done = ref(true);
  let raf = 0;
  let full = "";
  let startedAt = 0;
  let ticks = 0;
  let onTick: ((index: number) => void) | null = null;
  let onDone: (() => void) | null = null;

  const stop = () => {
    if (raf) cancelAnimationFrame(raf);
    raf = 0;
  };

  const type = (
    text: string,
    cps: number,
    tick?: (index: number) => void,
    finished?: () => void
  ) => {
    stop();
    full = text || "";
    shown.value = "";
    done.value = false;
    ticks = 0;
    onTick = tick ?? null;
    onDone = finished ?? null;

    if (!full) {
      done.value = true;
      onDone?.();
      return;
    }
    if (!cps || cps <= 0) {
      shown.value = full;
      done.value = true;
      onDone?.();
      return;
    }

    const chars = Array.from(full);
    startedAt = performance.now();
    const step = (now: number) => {
      const elapsed = (now - startedAt) / 1000;
      const target = Math.min(chars.length, Math.floor(elapsed * cps) + 1);
      if (target > ticks) {
        shown.value = chars.slice(0, target).join("");
        const delta = target - ticks;
        ticks = target;
        if (onTick && delta > 0) onTick(target);
      }
      if (ticks >= chars.length) {
        shown.value = full;
        done.value = true;
        raf = 0;
        onDone?.();
        return;
      }
      raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
  };

  const finish = () => {
    if (done.value) return;
    stop();
    shown.value = full;
    done.value = true;
    onDone?.();
  };

  const clear = () => {
    stop();
    full = "";
    shown.value = "";
    done.value = true;
  };

  onBeforeUnmount(stop);

  return { shown, done, type, finish, clear };
}
