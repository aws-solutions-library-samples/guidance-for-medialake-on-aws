/**
 * The drag list is a lazy chunk: `@dnd-kit` must not reach the base bundle through the block
 * screen. A static import is what puts a module in the entry chunk, so the screen may reach
 * the list only through `import()`, and must not import `@dnd-kit` itself.
 */
import { describe, expect, it } from 'vitest';
import draftEditorSource from '../DraftEditor.tsx?raw';
import listSource from '../FieldDisplayList.tsx?raw';

/** A static import's `from '<module>'` clause, which a dynamic `import('<module>')` lacks. */
const importsStatically = (source: string, module: string) =>
  new RegExp(`from\\s+['"]${module.replace(/[./@-]/g, '\\$&')}['"]`).test(source);

describe('the field display list chunk', () => {
  it('is reached from the block screen only through a dynamic import', () => {
    expect(draftEditorSource).toMatch(/lazy\(\(\) => import\('\.\/FieldDisplayList'\)\)/);
    expect(importsStatically(draftEditorSource, './FieldDisplayList')).toBe(false);
  });

  it('keeps @dnd-kit out of the block screen’s own imports', () => {
    expect(draftEditorSource).not.toMatch(/from\s+['"]@dnd-kit\//);
  });

  it('is where @dnd-kit is imported, as a default export a lazy import can take', () => {
    expect(importsStatically(listSource, '@dnd-kit/core')).toBe(true);
    expect(listSource).toMatch(/export default function FieldDisplayList/);
  });
});
