/**
 * Provenance: which rung of the resolution ladder answers a role.
 *
 * The tags are DERIVED, and these rows are what makes that safe to rely on. The definition
 * schema carries no provenance field — it is a cross-codebase contract validated at every
 * write — so the tag has to be computed from the same ladder the runtime resolves through:
 * the definition's binding, then the type's Presentation Block, then a designed fallback.
 *
 * "Overriding replaces the tag" therefore needs no bookkeeping: writing the binding moves
 * the role from `presentation` to `authored` because that is what the ladder does. The row
 * that proves it is the one that binds and re-reads.
 */

import { describe, expect, it } from 'vitest';
import type { ViewDefinitionBody } from '@/features/entities/view-renderer';
import { headerProvenance, presentationFieldFor, registryProvenance } from '../provenance';

const body = (header?: ViewDefinitionBody['header']): ViewDefinitionBody =>
  ({
    schemaVersion: '1',
    entityTypeId: 'person',
    ...(header ? { header } : {}),
  }) as ViewDefinitionBody;

const BLOCK = { titleField: 'fullName', subtitleField: 'role', thumbnailField: 'portrait' };

describe('headerProvenance', () => {
  it('is `authored` when the definition binds the role', () => {
    expect(headerProvenance(body({ titleBinding: 'stageName' }), 'title', BLOCK)).toBe('authored');
    expect(headerProvenance(body({ thumbnailBinding: 'headshot' }), 'thumbnail', BLOCK)).toBe(
      'authored'
    );
    expect(headerProvenance(body({ subtitleBindings: ['bio'] }), 'subtitle', BLOCK)).toBe(
      'authored'
    );
  });

  it('is `presentation` when the definition binds nothing and the type supplies the role', () => {
    // The page is NOT unconfigured: it already shows the type's own field, chosen once in the
    // Schema Builder for every surface that names the type.
    expect(headerProvenance(body(), 'title', BLOCK)).toBe('presentation');
    expect(headerProvenance(body(), 'subtitle', BLOCK)).toBe('presentation');
    expect(headerProvenance(body(), 'thumbnail', BLOCK)).toBe('presentation');
  });

  it('is `none` when neither answers', () => {
    // A type with no Block, and a Block whose roles are unset, land here for the same
    // observable reason: nothing resolves, so the reader gets the designed fallback.
    expect(headerProvenance(body(), 'title', null)).toBe('none');
    expect(headerProvenance(body(), 'title', {})).toBe('none');
    expect(headerProvenance(body(), 'title', undefined)).toBe('none');
  });

  it('OVERRIDING replaces the tag — the AC clause, as one transition', () => {
    const before = body();
    expect(headerProvenance(before, 'title', BLOCK)).toBe('presentation');
    const after = body({ titleBinding: 'stageName' });
    expect(headerProvenance(after, 'title', BLOCK)).toBe('authored');
  });

  it('treats a whitespace-only binding as no binding', () => {
    // A blank string is not a field name; reporting it as `authored` would tell an author
    // their empty box is the reason the page shows something else.
    expect(headerProvenance(body({ titleBinding: '   ' }), 'title', BLOCK)).toBe('presentation');
    expect(headerProvenance(body({ subtitleBindings: ['', ' '] }), 'subtitle', BLOCK)).toBe(
      'presentation'
    );
  });
});

describe('presentationFieldFor', () => {
  it('names the field the ladder would resolve, so the tag can say it', () => {
    expect(presentationFieldFor('title', BLOCK)).toBe('fullName');
    expect(presentationFieldFor('subtitle', BLOCK)).toBe('role');
    expect(presentationFieldFor('thumbnail', BLOCK)).toBe('portrait');
  });

  it('is null when the Block does not supply the role', () => {
    expect(presentationFieldFor('title', {})).toBeNull();
    expect(presentationFieldFor('title', null)).toBeNull();
  });
});

describe('registryProvenance', () => {
  it('reads absence as the registry answering, and a value as the author', () => {
    // An absent `pageSize` is a different document from an authored one that happens to
    // equal the default — and the author needs to be told which they are looking at.
    expect(registryProvenance(undefined)).toBe('registry');
    expect(registryProvenance(null)).toBe('registry');
    expect(registryProvenance('')).toBe('registry');
    expect(registryProvenance(25)).toBe('authored');
    expect(registryProvenance('compact')).toBe('authored');
    // Zero is a value someone chose, not an absence.
    expect(registryProvenance(0)).toBe('authored');
  });
});
