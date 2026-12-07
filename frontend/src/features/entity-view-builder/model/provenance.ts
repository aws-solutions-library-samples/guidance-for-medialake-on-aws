/**
 * Where a binding's value actually comes from — the `presentation` / `registry`
 * provenance tags.
 *
 * ## The tags are DERIVED, never stored
 *
 * The View Definition schema carries no provenance field on any binding, and it is a
 * cross-codebase contract validated at every write — adding one would be a coordinated
 * change to two codebases in order to record something both sides can already compute.
 *
 * They are computable because the runtime already resolves each of these roles through a
 * LADDER, written down in `view-renderer/headerBindings.ts`:
 *
 * ```
 * title:     header.titleBinding       → presentation.titleField     → entity.name → type label
 * subtitle:  header.subtitleBindings[] → [presentation.subtitleField] → none
 * thumbnail: header.thumbnailBinding   → presentation.thumbnailField → entity.thumbnail → monogram
 * ```
 *
 * So the tag is just "which rung answers":
 *
 * - **`authored`** — the definition binds it. The author is looking at their own choice.
 * - **`presentation`** — the definition binds nothing and the entity type's Presentation
 *   Block supplies the role. This is the tag that matters most: it tells an author the
 *   page already shows something sensible and that binding here OVERRIDES a type-wide
 *   decision made in the Schema Builder.
 * - **`registry`** — the definition binds nothing and the component registry's own
 *   default answers (a relationship section's page size, an asset section's aspect).
 * - **`none`** — neither of the two AUTHORABLE rungs answers.
 *
 * ## `none` is not "nothing renders"
 *
 * Two of the three ladders continue past the Block into rungs no author controls: a title
 * falls through to the entity's own `name` and then to the type label, and a thumbnail falls
 * through to the entity's own `thumbnail` and then to a monogram. So `none` means "no
 * authored answer and no type-wide answer" — the page still draws something, and the forms
 * that read this say which, because reading `none` as an empty state is exactly the
 * misunderstanding that leads an author to bind a field the page did not need.
 *
 * A subtitle is the one role where `none` really is nothing: the ladder ends at the Block.
 *
 * "Overriding replaces the tag" then needs no bookkeeping at all: writing the binding
 * moves the role from `presentation`/`registry` to `authored`, because that is what the
 * ladder does.
 */

import type { ViewDefinitionBody } from '@/features/entities/view-renderer';

/** Which rung of the resolution ladder answers a role. */
export type Provenance = 'authored' | 'presentation' | 'registry' | 'none';

/** The Presentation Block roles this feature reads (a subset of the projected block). */
export interface PresentationBlock {
  titleField?: string;
  subtitleField?: string;
  thumbnailField?: string;
}

/** The header roles that have a Presentation Block counterpart. */
export type HeaderRole = 'title' | 'subtitle' | 'thumbnail';

const PRESENTATION_FIELD: Record<HeaderRole, keyof PresentationBlock> = {
  title: 'titleField',
  subtitle: 'subtitleField',
  thumbnail: 'thumbnailField',
};

/**
 * The provenance of one header role.
 *
 * `presentation` may be `null` — a type that declares no Block — which is deliberately
 * distinguishable from a Block whose roles are all unset: the first cannot answer any
 * role, the second answers none of them, and both land on `none` here for the same
 * observable reason.
 */
export function headerProvenance(
  body: ViewDefinitionBody,
  role: HeaderRole,
  presentation: PresentationBlock | null | undefined
): Provenance {
  const header = body.header ?? {};
  const authored =
    role === 'title'
      ? isNonEmpty(header.titleBinding)
      : role === 'thumbnail'
        ? isNonEmpty(header.thumbnailBinding)
        : (header.subtitleBindings ?? []).some(isNonEmpty);
  if (authored) return 'authored';
  const fallback = presentation?.[PRESENTATION_FIELD[role]];
  return isNonEmpty(fallback) ? 'presentation' : 'none';
}

/** The field the ladder resolves for a role when the definition binds nothing. */
export function presentationFieldFor(
  role: HeaderRole,
  presentation: PresentationBlock | null | undefined
): string | null {
  const value = presentation?.[PRESENTATION_FIELD[role]];
  return isNonEmpty(value) ? value : null;
}

/**
 * The provenance of a value that has a REGISTRY default rather than a presentation one.
 *
 * Used for the relationship profile's sizes and an asset section's aspect: absent means
 * the registry's own number answers, which is a materially different thing to tell an
 * author than "nothing answers".
 */
export function registryProvenance(value: unknown): Provenance {
  if (value === undefined || value === null || value === '') return 'registry';
  return 'authored';
}

function isNonEmpty(value: string | undefined | null): value is string {
  return typeof value === 'string' && value.trim() !== '';
}
