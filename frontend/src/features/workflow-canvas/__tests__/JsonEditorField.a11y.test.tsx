/**
 * JsonEditorField — the description and error are DESCRIPTIONS, not part of the name.
 *
 * Monaco exposes an `ariaLabel` editor option but nothing for `aria-describedby`,
 * and the element that must carry it is Monaco's own `textarea`. With no path to
 * it, this field used to fold its description into the accessible NAME
 * (`"${label}. ${description}"`) just so it was announced at all — which conflates
 * the two and makes the name unstable as the description changes.
 *
 * `CodeEditor` → `MonacoCodeEditor` now thread an `ariaDescribedBy` through onto
 * that textarea, so the name is the label alone and the description/error are
 * associated by id.
 *
 * Monaco itself is stubbed: this asserts the WIRING (which ids are passed, and
 * that they resolve to the rendered description/error), which is the part that was
 * missing. The real editor's textarea receives the same value via the effect in
 * MonacoCodeEditor.
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { JsonEditorField } from '../components/fields/JsonEditorField';

const passed = vi.hoisted(() => ({
  ariaLabel: undefined as string | undefined,
  ariaDescribedBy: undefined as string | undefined,
}));

// Stub the shared editor: Monaco is ~2.7 MB and lazy, and what matters here is
// which aria props the field hands it.
vi.mock('@/shared/components/editor', () => ({
  JsonEditor: (props: { ariaLabel?: string; ariaDescribedBy?: string }) => {
    passed.ariaLabel = props.ariaLabel;
    passed.ariaDescribedBy = props.ariaDescribedBy;
    return <div data-testid="json-editor" />;
  },
}));

describe('JsonEditorField aria wiring', () => {
  it('names the editor with the label alone and describes it by id', () => {
    render(
      <JsonEditorField
        label="Input Template"
        description="Mapped onto each item"
        value={{ a: 1 }}
        onChange={() => {}}
      />
    );

    // The name is no longer "label. description".
    expect(passed.ariaLabel).toBe('Input Template');

    const describedBy = passed.ariaDescribedBy;
    expect(describedBy).toBeTruthy();
    // The id actually resolves to the rendered description.
    const description = screen.getByText('Mapped onto each item');
    expect(describedBy?.split(' ')).toContain(description.id);
  });

  it('includes the error in the description list when one is shown', () => {
    render(
      <JsonEditorField
        label="Input Template"
        description="Mapped onto each item"
        value={{}}
        onChange={() => {}}
        error="Required"
        touched
      />
    );

    const ids = passed.ariaDescribedBy?.split(' ') ?? [];
    expect(ids).toContain(screen.getByText('Mapped onto each item').id);
    expect(ids).toContain(screen.getByText('Required').id);
  });

  it('passes no describedby when there is nothing to describe', () => {
    render(<JsonEditorField label="Input Template" value={{}} onChange={() => {}} />);

    expect(passed.ariaLabel).toBe('Input Template');
    expect(passed.ariaDescribedBy).toBeUndefined();
  });
});
