import i18n from '@/i18n/i18n';
import type { SpaceLocales } from './types';

/**
 * The i18next namespace of one Space's strings. The shell's namespaces are fixed names with no
 * `space-` prefix, so a Space can never replace one of them. Space ids are lower-case letters,
 * digits and single hyphens, which i18next accepts in a namespace.
 */
export const spaceNamespace = (id: string): string => `space-${id}`;

/**
 * Adds a Space's language files to i18next, one namespace per Space. Called when the Space
 * loads, before it renders. Calling it again with the same files changes nothing.
 */
export function registerSpaceStrings(id: string, locales: SpaceLocales): void {
  for (const [language, strings] of Object.entries(locales)) {
    i18n.addResourceBundle(language, spaceNamespace(id), strings, true, true);
  }
}
