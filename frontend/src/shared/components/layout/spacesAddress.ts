/**
 * The addresses main draws as a bare "Page not found" (no layout) that Spaces has taken: a
 * Space (`/s`, `/s/<id>/...`) and the launcher (`/spaces`, and anything below it, which the
 * router would otherwise draw inside the layout). With the `spaces` release flag off, the switch
 * draws that bare page for them.
 *
 * `/settings/spaces` is not listed: main draws it, like any unknown `/settings/...` address,
 * inside the console layout, and with the flag off its route shows "Page not found" in the
 * console's outlet (`SpacesOnly`).
 *
 * Listed here, not read from `features/spaces/paths`, which is Spaces code that must stay out of
 * the entry chunk. `__tests__/AppLayout.switch.test.tsx` checks this list against the route tree.
 */
export const SPACES_ADDRESS = /^\/(s|spaces)(\/.*)?$/i;
