/**
 * firstFocusable — where a field's `focus()` lands.
 */

const FOCUSABLE =
  'input:not([type="hidden"]):not([disabled]), textarea:not([disabled]), select:not([disabled]), button:not([disabled]), [contenteditable="true"], [tabindex]:not([tabindex="-1"])';

/**
 * The element `focus()` lands on: the first focusable element inside the field, in DOM
 * order. That is the input of a text, number, ComboBox or select trigger, the first
 * option of a multiselect group, the editor of a JSON or code field, and the first row
 * of a key-value list, which is where a person correcting the field starts.
 */
export function firstFocusable(root: Element | null): HTMLElement | null {
  return (root?.querySelector(FOCUSABLE) as HTMLElement | null) ?? null;
}
