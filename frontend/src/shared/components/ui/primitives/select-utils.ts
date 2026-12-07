/**
 * Select helpers — call-site adapters for the Select contract.
 *
 * Lives beside `Select.tsx` rather than inside it because Fast Refresh (and
 * `react-refresh/only-export-components`) requires a component module to export
 * only components.
 */

/**
 * Adapts a non-nullable handler to Select's nullable contract by ignoring a
 * cleared selection.
 *
 * Use this for a Select with no clear affordance, where `null` is not a state
 * the user can reach. It exists so that "this control cannot be cleared" is an
 * explicit, greppable decision at the call site rather than a silently dropped
 * value inside the primitive — which is what hid the defect before: the
 * primitive's callback was typed `(key: string) => void`, so every consumer
 * looked null-safe while the primitive quietly swallowed React Aria's null.
 *
 * When a control SHOULD be clearable, take `(key: string | null) => void`
 * directly instead of reaching for this.
 */
export function ignoreCleared(handler: (key: string) => void): (key: string | null) => void {
  return (key) => {
    if (key !== null) {
      handler(key);
    }
  };
}
