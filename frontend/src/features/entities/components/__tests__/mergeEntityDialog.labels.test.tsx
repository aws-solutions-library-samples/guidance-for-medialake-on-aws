/**
 * The merge dialog's text fields are named by their visible labels (WCAG 1.3.1, 2.5.3).
 *
 * Kept apart from `mergeEntityDialog.test.tsx`, which stubs the field primitives: here the
 * real TextField / Label / Input render, because the wiring between them is what is tested.
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/hooks/useDebouncedValue', () => ({ useDebouncedValue: (v: unknown) => v }));
vi.mock('../../api', () => ({
  useEntities: () => ({ data: [] }),
  useMergeIdentity: () => ({ mutate: vi.fn(), isPending: false }),
}));
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/config/design-system', async () => {
  const primitives = await vi.importActual<typeof import('@/shared/components/ui/primitives')>(
    '@/shared/components/ui/primitives'
  );
  return {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    Dialog: ({ children, isOpen }: any) => (isOpen ? <div role="dialog">{children}</div> : null),
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    Button: ({ children }: any) => <button>{children}</button>,
    Select: () => null,
    SelectItem: () => null,
    TextField: primitives.TextField,
    Input: primitives.Input,
    Label: primitives.Label,
    toast: { success: vi.fn(), error: vi.fn() },
  };
});

import { MergeEntityDialog } from '../MergeEntityDialog';

describe('MergeEntityDialog field names', () => {
  it('names both text fields by their visible labels, keeping the placeholders as hints', () => {
    render(
      <MergeEntityDialog
        isOpen
        onClose={vi.fn()}
        entity={{ id: 'e1', name: 'Ana', entityTypeId: 'person' } as never}
      />
    );
    const search = screen.getByLabelText('MERGE.SEARCH_LABEL');
    expect(search).toHaveAttribute('placeholder', 'MERGE.SEARCH_PLACEHOLDER');
    const review = screen.getByLabelText('MERGE.REVIEW_LABEL');
    expect(review).toHaveAttribute('placeholder', 'MERGE.REVIEW_PLACEHOLDER');
  });
});
