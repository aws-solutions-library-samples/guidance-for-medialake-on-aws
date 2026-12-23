/**
 * The id of the Space the user has open, held outside React so the API client can read it.
 *
 * `ActiveSpaceId` sets it while a Space is on screen: `SpaceRoute` for a Space under `/s/`,
 * Console's frame for Console (`console`). The client sends it as `X-Space-Id` on every request
 * while it is set (shell requests such as the bell and the chat runtime included). Screens
 * under the shell bar alone, such as `/spaces` and `/me`, hold nothing and send no header. The
 * header is the caller's claim: the server logs it when well formed and decides nothing on it.
 */
export const SPACE_ID_HEADER = 'X-Space-Id';

let activeSpaceId: string | null = null;

export function getActiveSpaceId(): string | null {
  return activeSpaceId;
}

export function setActiveSpaceId(id: string): void {
  activeSpaceId = id;
}

/** Clears the holder, but only if `id` is still the active one (a replaced Space's late cleanup must not wipe its successor). Without `id`, always clears. */
export function clearActiveSpaceId(id?: string): void {
  if (id === undefined || activeSpaceId === id) activeSpaceId = null;
}
