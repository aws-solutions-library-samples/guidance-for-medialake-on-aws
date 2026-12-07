/**
 * Keyboard-first identity triage.
 *
 * Triage volume is the point: a reviewer works through a queue of unnamed clusters, and
 * reaching for a mouse on every one is the difference between a screen somebody uses and a
 * screen somebody abandons. This module is the *pure* half — resolving a key press to an
 * intent — so the guard rules can be asserted without mounting a workspace.
 *
 * The guards matter more than the mapping. A single-letter shortcut layer that does not
 * stand down while somebody is typing will eat the `d` out of a person's name, and the bug
 * looks like a broken text field rather than a shortcut. So: no modifiers, and never while
 * focus is in anything editable or in a listbox doing its own type-ahead.
 */

/** What a triage key press asks for. */
export type TriageAction = 'accept-suggestion' | 'defer' | 'next-candidate' | 'submit';

/**
 * The bindings, single keys, lowercase.
 *
 * Deliberately not arrow keys or Enter. Enter and Space already activate whatever control
 * has focus, and rebinding them at the document level would make the submit button and the
 * shortcut layer fight over the same press.
 */
export const TRIAGE_KEYS: Readonly<Record<string, TriageAction>> = {
  a: 'accept-suggestion',
  d: 'defer',
  n: 'next-candidate',
  s: 'submit',
};

/** The key bound to an action, for a legend. */
export function keyForAction(action: TriageAction): string {
  const found = Object.entries(TRIAGE_KEYS).find(([, value]) => value === action);
  return found ? found[0] : '';
}

/**
 * Roles that consume typed characters themselves.
 *
 * RAC's Select is a `combobox` button that does type-ahead over its options, so a bare `s`
 * while it has focus is the user selecting an option — not a submit.
 */
const TYPING_ROLES = ['textbox', 'searchbox', 'combobox', 'listbox', 'option', 'spinbutton'];

const TYPING_TAGS = ['INPUT', 'TEXTAREA', 'SELECT'];

/**
 * Whether the event target is somewhere a letter key means "type a letter".
 *
 * Checks ancestors, not just the target: a `contenteditable` region or a listbox delivers
 * key events on descendants.
 */
export function isTypingTarget(target: EventTarget | null): boolean {
  if (!target || !(target instanceof Element)) return false;
  if (TYPING_TAGS.includes(target.tagName)) return true;
  if (target instanceof HTMLElement && target.isContentEditable) return true;
  const roleSelector = TYPING_ROLES.map((role) => `[role="${role}"]`).join(',');
  return Boolean(target.closest(`${roleSelector},[contenteditable="true"]`));
}

/** The subset of a KeyboardEvent this resolution needs — so a test need not build one. */
export interface TriageKeyEvent {
  key: string;
  metaKey?: boolean;
  ctrlKey?: boolean;
  altKey?: boolean;
  shiftKey?: boolean;
  target?: EventTarget | null;
}

/**
 * The action a key press asks for, or null to leave the press alone.
 *
 * Any modifier disqualifies the press. `Cmd+A` selects all and `Ctrl+D` is a browser
 * binding; a triage layer that swallowed them would break behaviour the user did not opt
 * into, and there is no shortcut here worth that.
 */
export function resolveTriageAction(event: TriageKeyEvent): TriageAction | null {
  if (event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return null;
  if (isTypingTarget(event.target ?? null)) return null;
  if (event.key.length !== 1) return null;
  return TRIAGE_KEYS[event.key.toLowerCase()] ?? null;
}
