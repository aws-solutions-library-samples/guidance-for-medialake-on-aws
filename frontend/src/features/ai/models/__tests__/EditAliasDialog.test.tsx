/**
 * EditAliasDialog — an empty Display Name is explained, not just disabled.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { EditAliasDialog } from '../components/EditAliasDialog';
import type { Alias } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));
vi.mock('@/utils/logger');

const mockMutate = vi.fn();
vi.mock('../api', () => ({
  useUpdateAlias: () => ({ mutate: mockMutate, isPending: false }),
}));

const alias = { aliasId: 'tts', displayName: 'TTS', description: '' } as unknown as Alias;
const ERROR = 'AI_MODELS.ALIASES.FIELD_REQUIRED:{"field":"AI_MODELS.FIELDS.DISPLAY_NAME"}';
const save = () => screen.getByRole('button', { name: 'common:ACTIONS.SAVE' });

describe('EditAliasDialog', () => {
  beforeEach(() => vi.clearAllMocks());

  it('marks Display Name as required and shows no error when filled', () => {
    render(<EditAliasDialog isOpen onClose={() => {}} alias={alias} />);
    expect(screen.getByLabelText('AI_MODELS.FIELDS.DISPLAY_NAME *')).toBeRequired();
    expect(screen.queryByText(ERROR)).toBeNull();
    expect(save()).toBeEnabled();
  });

  it('explains an empty or whitespace-only Display Name and blocks Save', async () => {
    render(<EditAliasDialog isOpen onClose={() => {}} alias={alias} />);
    const input = screen.getByLabelText(/AI_MODELS.FIELDS.DISPLAY_NAME/);
    await userEvent.clear(input);
    await userEvent.type(input, '   ');
    expect(screen.getByText(ERROR)).toBeInTheDocument();
    expect(save()).toBeDisabled();
  });

  it('saves a trimmed Display Name', async () => {
    render(<EditAliasDialog isOpen onClose={() => {}} alias={alias} />);
    const input = screen.getByLabelText(/AI_MODELS.FIELDS.DISPLAY_NAME/);
    await userEvent.clear(input);
    await userEvent.type(input, '  Speech  ');
    await userEvent.click(save());
    expect(mockMutate.mock.calls[0][0]).toEqual({
      id: 'tts',
      data: { displayName: 'Speech', description: '' },
    });
  });
});
