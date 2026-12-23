/**
 * The two per-section "empty" flags, resolved in ONE place.
 *
 * `hideEmptyFields` hides what has no value INSIDE a section (a metadata field with no
 * value, a table column no loaded row fills). `hideWhenEmpty` hides the WHOLE section when
 * it has nothing to show.
 *
 * Each can be authored on the section and, page-wide, on `body.sectionDefaults`. The
 * contract's own `default` annotations are never applied by any validator (see
 * `isLinkingEnabled` for the same trap), so the precedence is spelled out here and nowhere
 * else:
 *
 *     section value  ??  body.sectionDefaults value  ??  built-in
 *
 * Built-in: `hideEmptyFields` ON (a column of "—" is noise nobody authored on purpose),
 * `hideWhenEmpty` OFF (a vanished section is surprising, so it is opt-in). Only a real
 * boolean counts as a value: a stored `"false"` or `null` falls through to the next level
 * instead of being read as truthy.
 *
 * Every reader goes through {@link resolveSectionFlags}; nothing reads
 * `section.hideEmptyFields` directly. The builder's inspector is the one exception, and
 * it reads the RAW value on purpose, because "Page default" is the property being absent.
 */

import type { ViewSectionDefaults, ViewSectionDefinition } from './types';

/** The built-in level of the precedence ladder. */
export const BUILT_IN_SECTION_DEFAULTS = {
  hideEmptyFields: true,
  hideWhenEmpty: false,
} as const satisfies Required<ViewSectionDefaults>;

export type ResolvedSectionFlags = Required<ViewSectionDefaults>;

function booleanOr(...candidates: unknown[]): boolean {
  for (const candidate of candidates) {
    if (typeof candidate === 'boolean') return candidate;
  }
  // Unreachable while the last candidate is a built-in, which is always a boolean.
  return false;
}

/** Resolve both flags for one section against the page's `sectionDefaults`. */
export function resolveSectionFlags(
  section: Pick<ViewSectionDefinition, 'hideEmptyFields' | 'hideWhenEmpty'>,
  pageDefaults?: ViewSectionDefaults | null
): ResolvedSectionFlags {
  return {
    hideEmptyFields: booleanOr(
      section.hideEmptyFields,
      pageDefaults?.hideEmptyFields,
      BUILT_IN_SECTION_DEFAULTS.hideEmptyFields
    ),
    hideWhenEmpty: booleanOr(
      section.hideWhenEmpty,
      pageDefaults?.hideWhenEmpty,
      BUILT_IN_SECTION_DEFAULTS.hideWhenEmpty
    ),
  };
}
