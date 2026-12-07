/**
 * CreateIndexModal — Component Tests
 *
 * Tests form validation: keyword requires schemaId, vector requires
 * dimensions/metric/modality. Tests form rendering and i18n usage.
 *
 */

import { render, screen, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';

// Mocks

const mockMutate = vi.fn();
const mockUseCreateSearchIndex = vi.fn();

vi.mock('../api', () => ({
  useCreateSearchIndex: () => mockUseCreateSearchIndex(),
}));

const tCalls: string[] = [];
const mockT = (key: string) => {
  tCalls.push(key);
  return key;
};

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: mockT,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@/hooks/useI18n', () => ({
  useI18n: () => ({
    t: mockT,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

// Imports (after mocks)

import { CreateIndexModal } from '../components/CreateIndexModal';

// Helper to select an option from a RAC Select component

function selectOption(triggerText: string, optionText: string) {
  const trigger = screen.getByText(triggerText);
  fireEvent.click(trigger);
  // RAC Select renders options in a listbox; use getAllByText to handle
  // duplicate text (trigger + option) and pick the listbox option
  const options = screen.getAllByText(optionText);
  const listboxOption = options.find((el) => el.closest('[role="option"]'));
  fireEvent.click(listboxOption || options[options.length - 1]);
}

// Tests

describe('CreateIndexModal', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    tCalls.length = 0;
    mockUseCreateSearchIndex.mockReturnValue({ mutate: mockMutate, isPending: false });
  });

  it('renders dialog with form fields when open', () => {
    render(<CreateIndexModal isOpen={true} onClose={vi.fn()} />);

    expect(screen.getAllByText('INDEXES.CREATE').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('INDEXES.FORM.NAME')).toBeInTheDocument();
    expect(screen.getByText('INDEXES.FORM.DESCRIPTION')).toBeInTheDocument();
    expect(screen.getByText('INDEXES.FORM.INDEX_TYPE')).toBeInTheDocument();
    expect(screen.getByText('INDEXES.FORM.STORAGE_BACKEND')).toBeInTheDocument();
  });

  it('disables create button when index type is not selected', () => {
    render(<CreateIndexModal isOpen={true} onClose={vi.fn()} />);

    const buttons = screen.getAllByText('INDEXES.CREATE');
    const submitBtn = buttons.find((el) => el.closest('button'));
    expect(submitBtn?.closest('button')).toBeDisabled();
  });

  it('shows keyword config fields when keyword type is selected', () => {
    render(<CreateIndexModal isOpen={true} onClose={vi.fn()} />);

    selectOption('INDEXES.FORM.SELECT_TYPE', 'INDEXES.TYPE.KEYWORD');

    expect(screen.getByText('INDEXES.FORM.KEYWORD_CONFIG')).toBeInTheDocument();
    expect(screen.getByText('INDEXES.FORM.SCHEMA')).toBeInTheDocument();
    expect(screen.getByText('INDEXES.FORM.ANALYZER_TYPE')).toBeInTheDocument();
  });

  it('shows vector config fields when vector type is selected', () => {
    render(<CreateIndexModal isOpen={true} onClose={vi.fn()} />);

    selectOption('INDEXES.FORM.SELECT_TYPE', 'INDEXES.TYPE.VECTOR');

    expect(screen.getByText('INDEXES.FORM.VECTOR_CONFIG')).toBeInTheDocument();
    expect(screen.getByText('INDEXES.FORM.DIMENSIONS')).toBeInTheDocument();
    expect(screen.getByText('INDEXES.FORM.SIMILARITY_METRIC')).toBeInTheDocument();
    expect(screen.getByText('INDEXES.FORM.MODALITY')).toBeInTheDocument();
    expect(screen.getByText('INDEXES.FORM.MODEL_ID')).toBeInTheDocument();
    expect(screen.getByText('INDEXES.FORM.MODEL_VERSION')).toBeInTheDocument();
  });

  it('does not call mutate when keyword form is missing schemaId', () => {
    render(<CreateIndexModal isOpen={true} onClose={vi.fn()} />);

    selectOption('INDEXES.FORM.SELECT_TYPE', 'INDEXES.TYPE.KEYWORD');

    // Fill name but leave schemaId empty
    const nameInput = screen.getByPlaceholderText('INDEXES.FORM.NAME_PLACEHOLDER');
    fireEvent.change(nameInput, { target: { value: 'My Keyword Index' } });

    // Click submit
    const buttons = screen.getAllByText('INDEXES.CREATE');
    const submitBtn = buttons.find((el) => el.closest('button:not(:disabled)'));
    if (submitBtn) fireEvent.click(submitBtn.closest('button')!);

    expect(mockMutate).not.toHaveBeenCalled();
  });

  it('does not call mutate when vector form is missing required fields', () => {
    render(<CreateIndexModal isOpen={true} onClose={vi.fn()} />);

    selectOption('INDEXES.FORM.SELECT_TYPE', 'INDEXES.TYPE.VECTOR');

    // Fill name but leave dimensions/metric/modality empty
    const nameInput = screen.getByPlaceholderText('INDEXES.FORM.NAME_PLACEHOLDER');
    fireEvent.change(nameInput, { target: { value: 'My Vector Index' } });

    // Click submit
    const buttons = screen.getAllByText('INDEXES.CREATE');
    const submitBtn = buttons.find((el) => el.closest('button:not(:disabled)'));
    if (submitBtn) fireEvent.click(submitBtn.closest('button')!);

    expect(mockMutate).not.toHaveBeenCalled();
  });

  it('uses i18n keys for all form labels and buttons', () => {
    render(<CreateIndexModal isOpen={true} onClose={vi.fn()} />);

    expect(tCalls).toContain('INDEXES.CREATE');
    expect(tCalls).toContain('INDEXES.FORM.NAME');
    expect(tCalls).toContain('INDEXES.FORM.DESCRIPTION');
    expect(tCalls).toContain('INDEXES.FORM.INDEX_TYPE');
    expect(tCalls).toContain('INDEXES.FORM.STORAGE_BACKEND');
    expect(tCalls).toContain('common:ACTIONS.CANCEL');
  });
});
