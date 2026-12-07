/**
 * Two adjustments to the DEFAULT theme's own in-player control bar, both through the
 * library's documented surface:
 *
 * 1. {@link retargetSkipButtons} — the theme's "ten frames" buttons become
 *    N-second skips. They are `<omakase-time-skip-button>` elements, whose `unit` and
 *    `amount` attributes are public; `chroming.getPlayerChromingElement` is the documented
 *    way to reach the theme's elements.
 *
 * 2. {@link installOmakaseShortcuts} — Omakase's keyboard shortcuts. The in-player chroming
 *    renders its `<media-controller>` with `nohotkeys` and has no shortcut option (1.3.1);
 *    only the standalone `ControlBar` has `keyboardShortcutsEnabled`. So a `ControlBar` is
 *    built with no visible UI — a hidden container — purely for its shortcuts. A shortcut
 *    binds only when its component is in the bar's template, and a hidden component keeps
 *    its shortcut; the template lists exactly the components whose shortcuts we want.
 *    Every action still goes through the player, so the visible in-player bar reflects it.
 */

/** The subset of `chroming` this module uses. */
export interface ChromingLike {
  getPlayerChromingElement: (querySelector: string) => Element | undefined | null;
}

/** Selectors of the DEFAULT theme's ten-frame buttons (class names from its template). */
export const TEN_FRAME_BUTTON_SELECTORS = {
  backward: '.omakase-player-ten-frames-backwards',
  forward: '.omakase-player-ten-frames-forward',
} as const;

/**
 * Turns the theme's ten-frame buttons into `seconds`-second skips. Idempotent. Returns
 * whether both buttons were found, so a caller can retry once the chroming exists.
 */
export function retargetSkipButtons(chroming: ChromingLike | undefined, seconds: number): boolean {
  if (!chroming || !(seconds > 0)) return false;
  let found = 0;
  for (const [direction, selector] of Object.entries(TEN_FRAME_BUTTON_SELECTORS)) {
    const button = chroming.getPlayerChromingElement(selector);
    if (!button) continue;
    found += 1;
    button.setAttribute('unit', 'second');
    button.setAttribute('amount', String(direction === 'backward' ? -seconds : seconds));
  }
  return found === 2;
}

/**
 * The shortcut-only template: the components whose Omakase shortcuts drive the player.
 * Pure. Rates are filtered to numbers because the string is parsed as HTML.
 *
 * Bound keys (Omakase defaults): Space play/pause, K pause + reset speed, ←/→ one frame,
 * Shift+←/→ ten frames, Ctrl/⌘+← rewind-and-play, Ctrl/⌘+→ play-and-rewind, Home/End,
 * L / Shift+L speed down/up, S mute, \ / Shift+\ volume, D captions, B timecode overlay,
 * F fullscreen.
 */
export function shortcutsTemplateHtml(playbackRates: readonly number[]): string {
  const rates = playbackRates.filter((rate) => Number.isFinite(rate) && rate > 0).join(',');
  return [
    '<omakase-control-bar-row>',
    '<omakase-play-button></omakase-play-button>',
    '<omakase-time-skip-button unit="frame" amount="-1"></omakase-time-skip-button>',
    '<omakase-time-skip-button unit="frame" amount="1"></omakase-time-skip-button>',
    '<omakase-time-skip-button unit="frame" amount="-10"></omakase-time-skip-button>',
    '<omakase-time-skip-button unit="frame" amount="10"></omakase-time-skip-button>',
    '<omakase-home-button></omakase-home-button>',
    '<omakase-end-button></omakase-end-button>',
    '<omakase-rewind-and-play-button></omakase-rewind-and-play-button>',
    '<omakase-play-and-rewind-button></omakase-play-and-rewind-button>',
    '<omakase-mute-button volume-flyout="up"></omakase-mute-button>',
    '<omakase-captions-toggle></omakase-captions-toggle>',
    `<omakase-playback-rate-selector rates="${rates}"></omakase-playback-rate-selector>`,
    '<omakase-time-toggle></omakase-time-toggle>',
    '<omakase-fullscreen-button></omakase-fullscreen-button>',
    '</omakase-control-bar-row>',
  ].join('');
}

/**
 * Prefix of the hidden elements' ids. Deliberately not the player id: `omakase-player.css`
 * styles `[id^='omakase-player-']` as a full-stage black box.
 */
export const SHORTCUTS_ID_PREFIX = 'ml-player-shortcuts-';

export function shortcutsIds(playerId: string) {
  return {
    containerId: `${SHORTCUTS_ID_PREFIX}${playerId}`,
    templateId: `${SHORTCUTS_ID_PREFIX}template-${playerId}`,
  };
}

interface ControlBarInstance {
  destroy(): void;
}

export interface ShortcutsDeps {
  /** The library's `ControlBar` (injected: the player module loads lazily). */
  ControlBar: new (config: Record<string, unknown>, player: unknown) => ControlBarInstance;
  onError?: (message: string, error: unknown) => void;
  /** Where the hidden elements go. Defaults to `document.body`. */
  parent?: HTMLElement;
}

/**
 * Turns on Omakase's keyboard shortcuts for `player`. Returns the teardown, which destroys
 * the shortcut bar and removes its elements; call it before the player is destroyed. A
 * failure is reported and leaves the page without shortcuts rather than breaking the player.
 */
export function installOmakaseShortcuts(
  player: unknown,
  { playerId, playbackRates }: { playerId: string; playbackRates: readonly number[] },
  { ControlBar, onError, parent }: ShortcutsDeps
): () => void {
  const host = parent ?? document.body;
  const { containerId, templateId } = shortcutsIds(playerId);
  // A re-init for the same player id must not leave a second bar behind.
  document.getElementById(containerId)?.remove();
  document.getElementById(templateId)?.remove();

  const container = document.createElement('div');
  container.id = containerId;
  container.hidden = true;
  container.setAttribute('aria-hidden', 'true');
  const template = document.createElement('template');
  template.id = templateId;
  template.innerHTML = shortcutsTemplateHtml(playbackRates);
  host.append(container, template);

  const removeElements = () => {
    container.remove();
    template.remove();
  };

  let bar: ControlBarInstance;
  try {
    bar = new ControlBar(
      {
        controlBarHTMLElementId: containerId,
        templateHTMLElementId: templateId,
        theme: 'DEFAULT',
        keyboardShortcutsEnabled: true,
      },
      player
    );
  } catch (error) {
    onError?.('[inPlayerControls] keyboard shortcuts unavailable', error);
    removeElements();
    return () => {};
  }

  let disposed = false;
  return () => {
    if (disposed) return;
    disposed = true;
    try {
      bar.destroy();
    } catch (error) {
      onError?.('[inPlayerControls] shortcut bar teardown failed', error);
    }
    removeElements();
  };
}

/** The focus-scoped shortcut owner that is armed now; at most one on the page. */
let activeScopedShortcuts: { release: () => void } | null = null;

/**
 * Binds a player's shortcuts only while the viewer is working in it: armed on a pointer
 * press or focus inside `container`, released on a press or focus anywhere outside it.
 * Arming one player releases whichever player held the keys before, so on a page with
 * several embedded players only the one in use answers Space or the arrows. Returns the
 * teardown, which removes the listeners and releases the shortcuts.
 */
export function createFocusScopedShortcuts(
  container: HTMLElement,
  install: () => () => void
): () => void {
  let teardown: (() => void) | null = null;
  const owner = {
    release: () => {
      teardown?.();
      teardown = null;
      if (activeScopedShortcuts === owner) activeScopedShortcuts = null;
    },
  };
  const arm = () => {
    if (teardown) return;
    if (activeScopedShortcuts && activeScopedShortcuts !== owner) activeScopedShortcuts.release();
    teardown = install();
    activeScopedShortcuts = owner;
  };
  // Outside is judged at the document: a press inside the chroming's shadow root is
  // retargeted to its host, which sits inside the container.
  const onOutside = (event: Event) => {
    const target = event.target;
    if (target instanceof Node && container.contains(target)) return;
    if (teardown) owner.release();
  };
  container.addEventListener('pointerdown', arm);
  container.addEventListener('focusin', arm);
  document.addEventListener('pointerdown', onOutside, true);
  document.addEventListener('focusin', onOutside, true);
  return () => {
    container.removeEventListener('pointerdown', arm);
    container.removeEventListener('focusin', arm);
    document.removeEventListener('pointerdown', onOutside, true);
    document.removeEventListener('focusin', onOutside, true);
    owner.release();
  };
}
