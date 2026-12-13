import { useMediaQuery } from '@heroui/react';

/**
 * The single breakpoint the whole WebUI keys off.
 *
 * Tailwind's ``md`` (768px) is the same value, so the JS and CSS sides stay in
 * sync: below it every layout switches to its "phone" shape (drawer sidebars,
 * single column, horizontally scrollable tables).
 */
export const MOBILE_QUERY = '(max-width: 767px)';

/**
 * Landscape phones.
 *
 * A rotated phone is wider than the breakpoint (e.g. 844x390) but there is no
 * room for a docked 288px sidebar, so it counts as "mobile" as well. The
 * height test is what keeps tablets out: a 1024x768 iPad is ``pointer: coarse``
 * too, but has plenty of vertical space and stays on the desktop layout.
 */
export const TOUCH_ONLY_QUERY = '(hover: none) and (pointer: coarse)';

export const COMPACT_LANDSCAPE_QUERY = `${TOUCH_ONLY_QUERY} and (max-height: 520px)`;

/** Either shape that should use the drawer / single-column layout. */
export const COMPACT_QUERY = `${MOBILE_QUERY}, ${COMPACT_LANDSCAPE_QUERY}`;

/**
 * Reads the breakpoint through ``matchMedia``.
 *
 * ``initializeWithValue`` makes the very first render already return the right
 * value, so the shell never flashes a desktop layout on a phone (or the other
 * way round) before the media-query listener kicks in.
 */
export function useIsMobile(): boolean {
  return useMediaQuery(COMPACT_QUERY, { initializeWithValue: true, defaultValue: false });
}

/**
 * True when the only pointing device is a finger.
 *
 * The layout can be "desktop shaped" on a phone (a browser's desktop-site mode
 * reports 980px+ wide), but the input is still a soft keyboard, where the
 * Enter key is the newline key. The composer keys its Enter behaviour off this
 * instead of the width alone so those phones behave like phones.
 */
export function useTouchOnly(): boolean {
  return useMediaQuery(TOUCH_ONLY_QUERY, { initializeWithValue: true, defaultValue: false });
}
