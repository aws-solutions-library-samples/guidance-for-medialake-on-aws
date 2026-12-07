/**
 * The two dashed class registers the renderer's empty and unbound states share.
 *
 * ## One home, because there were three copies of one of them
 *
 * The designed-empty register existed by VALUE in three modules —
 * `assets/AssetChrome.tsx`'s module-private `EMPTY_BOX`, `RelationshipEmpty`'s inline
 * `clsx(...)`, and `support/supportSectionModel.ts` — held together by a test that
 * compared TWO of the three. The third could be drifted (radius and padding both) with
 * every row still green, which is exactly the failure the arrangement was meant to
 * prevent. Now there is one value and the copies cannot exist.
 *
 * ## Why a `.ts` module and not an export from one of the `.tsx` chrome modules
 *
 * Not for the reason originally recorded. `eslint.config.js` sets
 * `'react-refresh/only-export-components': ['warn', {allowConstantExport: true}]`, so
 * exporting a `const` from a `.tsx` module costs **zero** warnings against the
 * zero-headroom budget — verified. (Exporting a **function** does warn, which is why
 * the identical argument about `edgeDateText` holds and the one about this
 * register did not.)
 *
 * The real reason is ownership: three chrome modules in three feature folders consume
 * these two strings, and none of them owns the register. A `.ts` module with no
 * component imports is the home a shared constant belongs in — it is importable from
 * both `.ts` models and `.tsx` components, and it keeps the class strings out of any
 * one story's file.
 *
 * ## The two registers are deliberately DIFFERENT shapes
 *
 * "Nobody configured this" and "this is configured and the honest answer is nothing"
 * are different facts, and a reader has to be able to tell them apart at a glance —
 * so the designed-empty block is centred with radius 12 and generous vertical padding,
 * and the authoring gap is left-aligned with radius 8 and even padding.
 */

/**
 * The DESIGNED-EMPTY register: dashed, radius 12, pad 22×16, centred.
 *
 * "This is configured, and the honest answer is nothing." Consumed by
 * `AssetEmpty` / `AssetFilteredEmpty`, `RelationshipEmpty` and `SupportEmptyBlock` —
 * the three renderers of the same state across several sections, which
 * `__tests__/supportSections.test.tsx` pins by comparing all three against this value.
 *
 * The map's tile ground is deliberately NOT a consumer: it composes the same SHAPE over
 * `--ev-marker-ground` instead of `--surface-bg`, because two background utilities of
 * equal specificity resolve by stylesheet order rather than by `className` order, so
 * overriding this string would have been a coin flip.
 */
export const DESIGNED_EMPTY_CLASS =
  'flex flex-col items-center rounded-xl border border-dashed px-4 py-[22px] text-center ' +
  'border-[var(--surface-border)] bg-[var(--surface-bg)]';

/**
 * The AUTHORING-GAP register: dashed, radius 8, pad 16, left-aligned.
 *
 * "Nobody configured this yet." Consumed by `SupportGapBlock`, `RelationshipUnbound`
 * and `MetadataTableSection`'s unbound state, which all held this string by value
 * before it had a home.
 *
 * `SectionPlaceholders`' frame is intentionally not a consumer — it carries no
 * `bg-[var(--surface-bg)]`, because it frames a section that has not been BUILT rather
 * than one that has not been bound.
 */
export const AUTHORING_GAP_CLASS =
  'rounded-lg border border-dashed border-[var(--surface-border)] bg-[var(--surface-bg)] p-4';
