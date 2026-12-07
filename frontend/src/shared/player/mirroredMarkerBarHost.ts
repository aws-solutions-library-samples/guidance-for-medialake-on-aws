/**
 * One set of marker bars drawn on two surfaces: the standalone control bar below the
 * picture and the player's own chroming, which only shows in fullscreen.
 *
 * Both surfaces draw a bar from a TRACK registered with the player, so each lane needs
 * only one track. This host creates the track once (on `primary`) and asks both surfaces
 * for a bar on it. Colour and selection are style rules keyed on the track and marker ids
 * (`player.ui`), so they apply to both drawings with no extra work. Visibility,
 * subscriptions and removal fan out to both.
 *
 * `primary` is the surface the user normally sees. A failure there is the registry's to
 * report (it tears the lane down). A failure on `mirror` is only logged: losing the
 * fullscreen copy of a lane must not cost the lane on the page.
 */

import type { MarkerBarHandle, MarkerBarHost } from './MarkerBarRegistry';

export function createMirroredMarkerBarHost(
  primary: MarkerBarHost,
  mirror: MarkerBarHost,
  onError?: (message: string, error: unknown) => void
): MarkerBarHost {
  return {
    ...primary,

    async createBar(trackId, config): Promise<MarkerBarHandle | undefined> {
      const [main, copy] = await Promise.allSettled([
        primary.createBar(trackId, config),
        mirror.createBar(trackId, config),
      ]);
      if (copy.status === 'rejected') {
        onError?.(`mirror marker bar failed for ${config.id}`, copy.reason);
      }
      if (main.status === 'rejected') {
        // The lane is gone on the page; do not leave an orphan copy behind in fullscreen.
        if (copy.status === 'fulfilled' && copy.value) mirror.removeBar(config.id);
        throw main.reason;
      }
      const handles = [main.value, copy.status === 'fulfilled' ? copy.value : undefined].filter(
        (handle): handle is MarkerBarHandle => !!handle
      );
      if (handles.length === 0) return undefined;
      return {
        setVisibility: (visible) => handles.forEach((handle) => handle.setVisibility(visible)),
        subscribe: (listener) => {
          const offs = handles.map((handle) => handle.subscribe(listener));
          return () => offs.forEach((off) => off());
        },
      };
    },

    removeBar(barId: string): void {
      primary.removeBar(barId);
      mirror.removeBar(barId);
    },
  };
}
