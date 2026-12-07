/**
 * Selected-marker and current-lane treatment, injected into the chroming.
 *
 * The chroming renders marker bars inside `media-theme`'s shadow root, so a document
 * stylesheet cannot reach them; the root is open and the library's own stylesheet is a
 * `<style>` inside it, so appending one more uses the same mechanism.
 *
 * Selection is spent on OPACITY, a RING and STACKING rather than colour, because colour
 * already carries two things: the lane (the token) and the entity (the hue within it).
 * See `marker-tokens.ts`.
 *
 * `MarkerOnChromingStyle.active` adds `.active-marker` to the element. That flag is what
 * is used; its default treatment is suppressed here.
 */

/** The `<style>` id, so a re-install replaces rather than stacks. */
const STYLE_ELEMENT_ID = 'ml-marker-selection-styles';

/**
 * Custom properties inherit through a shadow boundary, so `var(--…)` resolves to the
 * active theme without this file knowing about themes. Fallbacks cover the chroming
 * mounting before the theme layer paints.
 *
 * `!important` only where a library default competes. The chroming's rules are more
 * specific than anything this file can write without hardcoding its element structure
 * (`media-controller omakase-marker-bar …`), which would break on upgrade. Declarations
 * that contest nothing are left plain, so anything the library starts styling later
 * loses here gracefully.
 */
const SELECTION_CSS = `
/*
 * The selected marker is REPAINTED in a colour no lane uses — body plus the
 * start/end lines, so a selected span reads as one object.
 *
 * While selected it stops showing its lane/entity hue. Affordable because the panel
 * row for the same segment is highlighted and the lane is tinted.
 *
 * The colour is an override hook with a hardcoded default rather than a theme token:
 * selection is an affordance, so it reads the same in every theme. background-color
 * needs !important for a second reason beyond specificity — the chroming may set the
 * marker colour inline, and an author !important outranks a non-important inline
 * declaration.
 */
.active-marker .omakase-period-marker-rectangle,
.active-marker .omakase-period-marker-start-line,
.active-marker .omakase-period-marker-end-line,
.active-marker .omakase-moment-marker-circle,
.active-marker .omakase-moment-marker-line {
  background-color: var(--marker-selection-fill, #ff6a00) !important;
  opacity: 1 !important;
}

/*
 * Taller as well as repainted — 11px against its neighbours' 7px.
 *
 * The negative margin is what keeps it CENTRED. A 7px marker sits with 4px clear
 * above and below in a 15px lane, and height alone grows downward from that fixed
 * top, so the marker would drift toward the lane's floor as it got taller. Pulling
 * up by half the growth restores the balance: measured 2px clear above and 2px
 * below at 11px. Margin rather than a transform because the library uses transforms
 * on some of these elements and this avoids fighting one.
 *
 * 11px is the ceiling worth taking. It is what the library's own (unreachable)
 * active rules were written for, it leaves the lane's top and bottom edges visible
 * so the row still reads as a row, and it stays clear of the 15px lane. 13px fits
 * but crowds those edges.
 *
 * Applied to the BODY only. The start/end lines bracket the span and are already
 * full height, and the moment circle is round — growing either distorts rather
 * than emphasises.
 */
.active-marker .omakase-period-marker-rectangle {
  height: 11px !important;
  margin-top: -2px !important;
}
.active-marker {
  z-index: 2;
}

/*
 * The band the library's "active" flag reveals stays SUPPRESSED.
 *
 * With the marker itself repainted there is nothing for it to add, and a
 * translucent block behind a solid orange bar only muddies its edges.
 */
.active-marker .omakase-period-marker-selected-area,
.active-marker .omakase-moment-marker-selected-area {
  opacity: 0 !important;
  border: 0 !important;
  box-shadow: none !important;
}

/*
 * "You are on this lane."
 *
 * Declarative rather than a class the app has to set: :has() lets the lane
 * respond to a selection ANYWHERE inside it, so nothing has to reach into the
 * shadow DOM to tag the bar, and the tint cannot desync from the marker. The
 * chroming exposes no per-bar style API at all (ChromingMarkerBarConfig is
 * {id, visible}), so CSS is the only route to lane chrome.
 *
 * Progressive enhancement: where :has() is unsupported the lane simply does not
 * tint and the marker treatment above still carries the whole signal.
 */
.omakase-marker-bar-container:has(.active-marker) {
  background-color: color-mix(in oklab, var(--color-primary, #2563eb) 14%, transparent);
}
`;

/** Find the chroming's theme element under a player container, if it exists yet. */
function findMediaTheme(host: HTMLElement): Element | null {
  return host.matches('media-theme') ? host : host.querySelector('media-theme');
}

function injectInto(mediaTheme: Element): boolean {
  const root = mediaTheme.shadowRoot;
  // A closed root would return null. The chroming's is open — that is what makes
  // this possible — but a future library version could close it, and a missing
  // treatment must not throw on every player mount.
  if (!root) return false;
  if (root.getElementById?.(STYLE_ELEMENT_ID)) return true;
  const style = document.createElement('style');
  style.id = STYLE_ELEMENT_ID;
  style.textContent = SELECTION_CSS;
  root.appendChild(style);
  return true;
}

/**
 * Install the treatment for one player, returning a cleanup.
 *
 * The chroming's web components are constructed asynchronously, so the
 * `media-theme` element usually does NOT exist when the player's constructor
 * resolves. Rather than poll or guess a delay, watch the container until it
 * appears and inject once — then stop watching, because the styles outlive any
 * later re-render of the chroming's internals.
 */
export function installMarkerSelectionStyles(playerElementId: string): () => void {
  if (typeof document === 'undefined') return () => {};

  const host = document.getElementById(playerElementId);
  if (!host) return () => {};

  let observer: MutationObserver | null = null;
  let injectedRoot: ShadowRoot | null = null;

  const attempt = (): boolean => {
    const mediaTheme = findMediaTheme(host);
    if (!mediaTheme) return false;
    const ok = injectInto(mediaTheme);
    if (ok) injectedRoot = mediaTheme.shadowRoot;
    // Stop watching either way: a root we cannot inject into will not become
    // injectable, and retrying on every mutation would run on every playhead tick.
    return true;
  };

  if (!attempt()) {
    observer = new MutationObserver(() => {
      if (attempt()) {
        observer?.disconnect();
        observer = null;
      }
    });
    observer.observe(host, { childList: true, subtree: true });
  }

  return () => {
    observer?.disconnect();
    observer = null;
    // Remove our own element only. The container is usually gone by now (the
    // player's teardown empties it), so this is for the case where the same
    // container is reused for a new player.
    injectedRoot?.getElementById?.(STYLE_ELEMENT_ID)?.remove();
    injectedRoot = null;
  };
}

/**
 * Prefix every selector of a flat stylesheet (no at-rules, no nesting — which is what
 * {@link SELECTION_CSS} is) with `scope`, so a document-level copy cannot reach anything
 * outside it. Comments are dropped; they carry no rules.
 */
export function scopeSelectionCss(css: string, scope: string): string {
  return css
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .split('}')
    .map((block) => {
      const open = block.indexOf('{');
      if (open < 0) return '';
      const selectors = block
        .slice(0, open)
        .split(',')
        .map((selector) => selector.trim())
        .filter(Boolean)
        .map((selector) => `${scope} ${selector}`)
        .join(',\n');
      return `${selectors} {${block.slice(open + 1)}}`;
    })
    .filter(Boolean)
    .join('\n');
}

/** The `<style>` id of the document-level copy. */
const DOCUMENT_STYLE_ELEMENT_ID = 'ml-marker-selection-styles-document';

/**
 * Install the same treatment for marker bars rendered in the DOCUMENT rather than in the
 * chroming's shadow root — the standalone control bar's (`PlayerControlBar`), whose
 * `<omakase-marker-bars>` is ordinary light DOM. A shadow-root stylesheet cannot reach it,
 * and without this a selected marker on the control bar would show the library's own
 * translucent band instead of the app's treatment.
 *
 * Scoped to `scope` so it cannot touch anything else on the page. Idempotent and never
 * removed: it is one small stylesheet, shared by every control bar, and selectors that
 * match nothing cost nothing.
 */
export function installDocumentMarkerSelectionStyles(scope: string): void {
  if (typeof document === 'undefined') return;
  if (document.getElementById(DOCUMENT_STYLE_ELEMENT_ID)) return;
  const style = document.createElement('style');
  style.id = DOCUMENT_STYLE_ELEMENT_ID;
  style.textContent = scopeSelectionCss(SELECTION_CSS, scope);
  document.head.appendChild(style);
}

/** Exported for the tests, which assert the treatment's shape rather than its text. */
export const MARKER_SELECTION_STYLE_ID = STYLE_ELEMENT_ID;
export const MARKER_SELECTION_CSS = SELECTION_CSS;
