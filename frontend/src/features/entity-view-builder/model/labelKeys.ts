/**
 * Locale keys for the wire's hyphenated enum values.
 *
 * A component type (`asset-gallery`) and an arrangement (`rail`) arrive from the wire
 * spelled the wire's way, but locale keys in this repo are SCREAMING_SNAKE_CASE — a
 * convention the i18n suite enforces on every key. The transform lives here rather than
 * inline at the four call sites so the mapping cannot drift between them, following the
 * precedent already set by `themeStore` (`tokyo-night` → `THEMES.TOKYO_NIGHT`) and the
 * regions satellite columns (`REGIONS.TYPE.*`).
 *
 * Neither helper invents a fallback key: a fallback that names a key no locale defines
 * only turns a missing label into a rendered key string. Callers hold a real section
 * definition, so the component is always the registry's own id.
 */

/** `asset-gallery` → `VIEW_BUILDER.COMPONENT.ASSET_GALLERY`. */
export const componentLabelKey = (component: string) =>
  `VIEW_BUILDER.COMPONENT.${component.toUpperCase().replace(/-/g, '_')}`;

/** `relationship-list` → `VIEW_BUILDER.LIBRARY.DESC.RELATIONSHIP_LIST`: a library row's one-line description. */
export const libraryDescriptionKey = (component: string) =>
  `VIEW_BUILDER.LIBRARY.DESC.${component.toUpperCase().replace(/-/g, '_')}`;

/** `time-place` → `VIEW_BUILDER.LIBRARY.GROUP.TIME_PLACE`: a library group heading. */
export const libraryGroupKey = (group: string) =>
  `VIEW_BUILDER.LIBRARY.GROUP.${group.toUpperCase().replace(/-/g, '_')}`;

/** `rail` → `VIEW_BUILDER.ARRANGEMENT.RAIL`; an absent arrangement is the platform's `rail`. */
export const arrangementLabelKey = (arrangement: string | undefined) =>
  `VIEW_BUILDER.ARRANGEMENT.${(arrangement ?? 'rail').toUpperCase().replace(/-/g, '_')}`;
