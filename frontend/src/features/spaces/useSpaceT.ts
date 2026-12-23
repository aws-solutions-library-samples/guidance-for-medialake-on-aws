import { useTranslation } from 'react-i18next';
import { useSpace } from './context';
import { spaceNamespace } from './strings';

/** The translate function. Space keys are not in the static resources, so it takes any key. */
type SpaceT = (key: string, options?: Record<string, unknown>) => string;

/**
 * Translate with the active Space's own strings (`locales/<language>.json` of its folder).
 * A key the Space lacks falls back to its English file, then to the shell's `common`
 * namespace, like every other namespace. Throws outside a Space, like `useSpace()`.
 *
 * Typing: i18next types keys from the static `resources` in `i18n.ts`. A Space's files are
 * added at run time, so they are not in that type. The returned function takes a plain
 * string, and the `i18n-key-sync` hook checks each literal key a Space uses against that
 * Space's `locales/en.json`.
 */
export function useSpaceT(): SpaceT {
  const { id } = useSpace();
  const { t } = useTranslation(spaceNamespace(id) as never);
  return t as unknown as SpaceT;
}
