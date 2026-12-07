/**
 * DOM helpers for the tour engine: anchor selectors, waiting for an anchor to
 * render, and the "user is typing" guard used before anything auto-opens.
 */

/** Attribute every tour target carries. */
export const ANCHOR_ATTR = 'data-onboarding';

/** Spread onto a JSX element to make it a tour target: `<div {...onboardingAnchor('search')} />`. */
export function onboardingAnchor(id: string): { 'data-onboarding': string } {
  return { [ANCHOR_ATTR]: id } as { 'data-onboarding': string };
}

/** CSS selector for a tour anchor. Ids are code-defined, but quote-escape anyway. */
export function anchorSelector(id: string): string {
  return `[${ANCHOR_ATTR}="${id.replace(/"/g, '\\"')}"]`;
}

/**
 * Anchors every page is assumed to have, with a fallback when the page does not
 * carry the attribute. `page-header` is placed by the shared PageHeader, but a
 * third of the pages still hand-roll their title block; for those, "the page
 * header" is the block around the main `<h1>`.
 */
const FALLBACKS: Record<string, () => HTMLElement | null> = {
  'page-header': () => {
    const h1 =
      document.querySelector<HTMLElement>('main h1') ?? document.querySelector<HTMLElement>('h1');
    if (!h1) return null;
    // Walk up from the h1 while the block stays header-sized: a title row with its
    // description and actions, not the page. Stop at the first ancestor taller than a
    // third of the viewport: that is the content, and spotlighting it pushes the card
    // off screen.
    const maxHeight = window.innerHeight / 3;
    let block: HTMLElement = h1;
    let parent = h1.parentElement;
    for (let depth = 0; parent && depth < 3; depth += 1) {
      if (parent.tagName === 'MAIN' || parent.getBoundingClientRect().height > maxHeight) break;
      block = parent;
      if (parent.tagName === 'HEADER') break;
      parent = parent.parentElement;
    }
    return isVisible(block) ? block : h1;
  },
};

function isVisible(el: HTMLElement): boolean {
  const rect = el.getBoundingClientRect();
  return rect.width > 0 || rect.height > 0;
}

/** The first VISIBLE element carrying the anchor (hidden duplicates are skipped). */
export function findAnchor(id: string): HTMLElement | null {
  const all = document.querySelectorAll<HTMLElement>(anchorSelector(id));
  for (const el of all) if (isVisible(el)) return el;
  const fallback = FALLBACKS[id]?.();
  return fallback && isVisible(fallback) ? fallback : null;
}

/**
 * Resolve once the anchor renders (and has a size), or null after `timeoutMs`.
 * Polls on animation frames rather than observing mutations: layout-only changes
 * (a lane sliding open, a lazy panel measuring itself) never mutate the DOM but do
 * make an element visible, and a frame poll catches both for a bounded time.
 */
export function waitForAnchor(
  id: string,
  { timeoutMs = 6000, signal }: { timeoutMs?: number; signal?: AbortSignal } = {}
): Promise<HTMLElement | null> {
  return new Promise((resolve) => {
    const deadline = performance.now() + timeoutMs;
    let frame = 0;
    const tick = () => {
      if (signal?.aborted) return resolve(null);
      const el = findAnchor(id);
      if (el) return resolve(el);
      if (performance.now() >= deadline) return resolve(null);
      frame = requestAnimationFrame(tick);
    };
    signal?.addEventListener('abort', () => {
      cancelAnimationFrame(frame);
      resolve(null);
    });
    tick();
  });
}

/** Whether the element is fully inside the viewport. */
export function isInViewport(el: HTMLElement): boolean {
  const r = el.getBoundingClientRect();
  return (
    r.top >= 0 && r.left >= 0 && r.bottom <= window.innerHeight && r.right <= window.innerWidth
  );
}

/**
 * True when the user is actively typing — an input, textarea, or contenteditable
 * owns focus. Auto-opening anything then steals focus mid-keystroke and swallows
 * what was typed.
 */
export function isTextEntryFocused(): boolean {
  const active = document.activeElement;
  if (!(active instanceof HTMLElement)) return false;
  return active.tagName === 'INPUT' || active.tagName === 'TEXTAREA' || active.isContentEditable;
}

/** Whether the user asked the OS for reduced motion. */
export function prefersReducedMotion(): boolean {
  return typeof window.matchMedia === 'function'
    ? window.matchMedia('(prefers-reduced-motion: reduce)').matches
    : false;
}
