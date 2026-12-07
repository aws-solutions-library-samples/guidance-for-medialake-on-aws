/**
 * UploadDestinationPicker — options say which target is which.
 *
 * The managed intake connector and the upload alias into it share a name, so the
 * picker used to list "Media Lake intake" twice with nothing to tell them apart.
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, options?: Record<string, string>) => {
      const template = options?.defaultValue ?? key;
      return template.replace(/{{(\w+)}}/g, (_, name: string) => options?.[name] ?? '');
    },
  }),
}));

const mockTargets = vi.fn();
vi.mock('../../hooks/useUploadTargets', () => ({
  useUploadTargets: () => ({ data: mockTargets() }),
  useUploadLocations: () => ({ data: { recent: [], favorites: [] } }),
}));

import { UploadDestinationPicker } from '../UploadDestinationPicker';

const NONE = { target: undefined } as never;

function optionLabels(): string[] {
  return Array.from(screen.getByRole('combobox').querySelectorAll('option'))
    .map((option) => option.textContent ?? '')
    .filter((label) => label && !label.includes('Select'));
}

describe('UploadDestinationPicker', () => {
  it('names the kind of target when a connector and an alias share a name', () => {
    mockTargets.mockReturnValue([
      { type: 'alias', id: 'a-1', displayName: 'Media Lake intake' },
      { type: 'connector', id: 'c-1', displayName: 'Media Lake intake' },
    ]);
    render(<UploadDestinationPicker value={NONE} onChange={vi.fn()} />);
    expect(optionLabels()).toEqual([
      'Media Lake intake (upload alias)',
      'Media Lake intake (connector)',
    ]);
  });

  it('leaves distinct names alone', () => {
    mockTargets.mockReturnValue([
      { type: 'alias', id: 'a-1', displayName: 'Marketing drop' },
      { type: 'connector', id: 'c-1', displayName: 'Media Lake intake' },
    ]);
    render(<UploadDestinationPicker value={NONE} onChange={vi.fn()} />);
    expect(optionLabels()).toEqual(['Marketing drop', 'Media Lake intake']);
  });
});
