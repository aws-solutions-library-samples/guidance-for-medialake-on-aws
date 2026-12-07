/**
 * The active theme's marker-colour palette.
 *
 * The bridge between the theme store and every marker/lane surface. Marker
 * colours are deliberately NOT CSS variables (Konva cannot read a custom
 * property — see `config/marker-colors.ts`), so a consumer needs the palette as
 * data. Reading it through a hook is what makes a theme or light/dark switch
 * repaint DOM lane chips: the store updates, this re-renders, colours resolve
 * again.
 *
 * Falls back to the built-in dark palette when the store has no resolved theme
 * yet. That state is real, not defensive: a component rendered before theme
 * initialisation — or in a unit test with no store provider — must still paint a
 * lane colour rather than push `undefined` into a style attribute.
 */

import { useResolvedTheme } from '@/stores/themeStore';
import { builtinMarkerPalette, type MarkerTokenPalette } from '@/config/marker-tokens';

export function useMarkerPalette(): MarkerTokenPalette {
  return useResolvedTheme()?.markerPalette ?? builtinMarkerPalette('dark');
}
