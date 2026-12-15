import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));

vi.mock('@/shared/components/ui/primitives', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/components/ui/primitives')>()),
  toast: { success: vi.fn(), error: vi.fn() },
}));

const m = vi.hoisted(() => ({
  filters: { query: '' } as Record<string, unknown>,
  preview: vi.fn(),
  create: vi.fn(),
  update: vi.fn(),
}));

vi.mock('@/features/search', () => ({
  useSearchFilters: () => m.filters,
  useContentSearch: () => ({ data: undefined, isLoading: false, isError: false }),
  SearchFacetPanel: () => null,
}));

vi.mock('../../api', () => ({
  useRuleFields: () => ({
    isError: false,
    data: {
      target: 'asset',
      schemaVersion: 1,
      limits: { maxDepth: 5, maxLeafClauses: 20 },
      fields: [
        { fieldId: 'media_type', type: 'keyword', operators: ['in', 'exists'] },
        { fieldId: 'duration', type: 'float', operators: ['range', 'exists'] },
      ],
    },
  }),
  usePreviewRule: () => ({ mutate: m.preview, isPending: false }),
  useCreateRule: () => ({ mutate: m.create, isPending: false }),
  useUpdateRule: () => ({ mutate: m.update, isPending: false }),
}));

import type { CollectionRule } from '../../types';
import { RuleEditor } from '../RuleEditor';

const WAIT = { timeout: 3000 };

beforeEach(() => {
  vi.clearAllMocks();
  m.filters = { query: '' };
  // Search answers every preview with a count.
  m.preview.mockImplementation((_args, callbacks) =>
    callbacks.onSuccess({ target: 'asset', count: 7 })
  );
});

function setup(rule?: CollectionRule) {
  const onDone = vi.fn();
  const onCancel = vi.fn();
  render(<RuleEditor collectionId="c-1" rule={rule} onDone={onDone} onCancel={onCancel} />);
  return { onDone, onCancel, user: userEvent.setup() };
}

describe('RuleEditor: start from current search', () => {
  it('converts the search filters and lists the parts a rule cannot hold', async () => {
    m.filters = {
      query: 'sunset',
      facetValues: { media_type: ['video'], speaker: ['ana'] },
    };
    const { user } = setup();

    await user.click(screen.getByTestId('rule-from-search'));

    expect(screen.getByTestId('rule-leaf-value')).toHaveValue('video');
    const notice = screen.getByTestId('rule-unconverted');
    expect(notice).toHaveTextContent('RULES.UNCONVERTED_TITLE');
    expect(within(notice).getByText(/RULES\.UNCONVERTED\.QUERY sunset/)).toBeVisible();
    expect(within(notice).getByText(/RULES\.UNCONVERTED\.FIELD speaker/)).toBeVisible();
  });

  it('says so when everything converted', async () => {
    m.filters = { query: '', facetValues: { media_type: ['video'] } };
    const { user } = setup();
    await user.click(screen.getByTestId('rule-from-search'));
    expect(screen.getByTestId('rule-unconverted')).toHaveTextContent('RULES.CONVERTED_ALL');
  });
});

describe('RuleEditor: starting from the open search', () => {
  it('converts the search filters on its own when asked to', async () => {
    m.filters = { query: '', facetValues: { media_type: ['video'] } };
    render(
      <RuleEditor collectionId="c-1" startFromCurrentSearch onDone={vi.fn()} onCancel={vi.fn()} />
    );
    await waitFor(() => expect(screen.getByTestId('rule-leaf-value')).toHaveValue('video'));
    expect(screen.getByTestId('rule-unconverted')).toHaveTextContent('RULES.CONVERTED_ALL');
  });

  it('leaves the document empty without the flag', () => {
    m.filters = { query: '', facetValues: { media_type: ['video'] } };
    setup();
    expect(screen.queryByTestId('rule-leaf-value')).toBeNull();
  });
});

describe('RuleEditor: preview and save', () => {
  it('counts what a complete rule matches, and asks nothing for an incomplete one', async () => {
    m.filters = { query: '', facetValues: { media_type: ['video'] } };
    const { user } = setup();

    expect(screen.getByTestId('rule-preview')).toHaveTextContent('RULES.PROBLEM.EMPTY');
    await user.click(screen.getByTestId('rule-from-search'));

    await waitFor(
      () => expect(screen.getByTestId('rule-preview')).toHaveTextContent('RULES.PREVIEW_COUNT 7'),
      WAIT
    );
    expect(m.preview).toHaveBeenCalledTimes(1);
    expect(m.preview.mock.calls[0][0]).toEqual({
      collectionId: 'c-1',
      data: {
        document: {
          schemaVersion: 1,
          target: 'asset',
          match: { op: 'and', clauses: [{ field: 'media_type', op: 'in', value: ['video'] }] },
        },
      },
    });
  });

  it('warns, without blocking the save, when nothing matches', async () => {
    m.filters = { query: '', facetValues: { media_type: ['video'] } };
    m.preview.mockImplementation((_args, callbacks) =>
      callbacks.onSuccess({ target: 'asset', count: 0 })
    );
    const { user } = setup();
    expect(screen.queryByTestId('rule-preview-zero')).toBeNull();
    await user.click(screen.getByTestId('rule-from-search'));
    await waitFor(
      () =>
        expect(screen.getByTestId('rule-preview-zero')).toHaveTextContent(
          'RULES.PREVIEW_ZERO_WARNING'
        ),
      WAIT
    );
  });

  it('shows no zero-match warning when something matches', async () => {
    m.filters = { query: '', facetValues: { media_type: ['video'] } };
    const { user } = setup();
    await user.click(screen.getByTestId('rule-from-search'));
    await waitFor(
      () => expect(screen.getByTestId('rule-preview')).toHaveTextContent('RULES.PREVIEW_COUNT 7'),
      WAIT
    );
    expect(screen.queryByTestId('rule-preview-zero')).toBeNull();
  });

  it('creates the rule with its name and document once both are complete', async () => {
    m.filters = { query: '', facetValues: { media_type: ['video'] } };
    const { user, onDone } = setup();
    m.create.mockImplementation((_args, callbacks) => callbacks.onSuccess());

    await user.click(screen.getByTestId('rule-from-search'));
    expect(screen.getByTestId('rule-save')).toBeDisabled();
    await user.type(screen.getByTestId('rule-name'), 'Videos');
    await user.click(screen.getByTestId('rule-save'));

    expect(m.create).toHaveBeenCalledTimes(1);
    expect(m.create.mock.calls[0][0]).toEqual({
      collectionId: 'c-1',
      data: {
        name: 'Videos',
        document: {
          schemaVersion: 1,
          target: 'asset',
          match: { op: 'and', clauses: [{ field: 'media_type', op: 'in', value: ['video'] }] },
        },
      },
    });
    expect(onDone).toHaveBeenCalled();
  });

  it("shows Search's validation messages on the condition they name", async () => {
    m.filters = { query: '', facetValues: { media_type: ['video'] } };
    const { user, onDone } = setup();
    m.create.mockImplementation((_args, callbacks) =>
      callbacks.onError({
        code: 'VALIDATION_ERROR',
        details: {
          violations: [{ field: 'match.clauses[0].value[0]', message: 'INVALID_VALUE: too long' }],
        },
      })
    );

    await user.click(screen.getByTestId('rule-from-search'));
    await user.type(screen.getByTestId('rule-name'), 'Videos');
    await user.click(screen.getByTestId('rule-save'));

    expect(within(screen.getByTestId('rule-condition')).getByRole('alert')).toHaveTextContent(
      'INVALID_VALUE: too long'
    );
    expect(screen.getByTestId('rule-save-error')).toHaveTextContent('RULES.ERROR.INVALID');
    expect(onDone).not.toHaveBeenCalled();
  });

  it('explains a rule limit refusal', async () => {
    m.filters = { query: '', facetValues: { media_type: ['video'] } };
    const { user } = setup();
    m.create.mockImplementation((_args, callbacks) =>
      callbacks.onError({ code: 'RULE_LIMIT_EXCEEDED' })
    );
    await user.click(screen.getByTestId('rule-from-search'));
    await user.type(screen.getByTestId('rule-name'), 'Videos');
    await user.click(screen.getByTestId('rule-save'));
    expect(screen.getByTestId('rule-save-error')).toHaveTextContent('RULES.ERROR.LIMIT');
  });

  it('edits an existing rule against its version and keeps its target fixed', async () => {
    const rule: CollectionRule = {
      ruleId: 'r-1',
      collectionId: 'c-1',
      name: 'Old name',
      document: {
        schemaVersion: 1,
        target: 'asset',
        match: { op: 'and', clauses: [{ field: 'media_type', op: 'in', value: ['audio'] }] },
      },
      ruleVersion: 4,
      state: 'ready',
      createdAt: '',
      createdBy: '',
      updatedAt: '',
      updatedBy: '',
    };
    const { user } = setup(rule);
    m.update.mockImplementation((_args, callbacks) => callbacks.onSuccess());

    expect(screen.getByTestId('rule-target-fixed')).toBeInTheDocument();
    expect(screen.queryByTestId('rule-target')).not.toBeInTheDocument();

    await user.clear(screen.getByTestId('rule-name'));
    await user.type(screen.getByTestId('rule-name'), 'New name');
    await user.click(screen.getByTestId('rule-save'));

    expect(m.update.mock.calls[0][0]).toEqual({
      collectionId: 'c-1',
      ruleId: 'r-1',
      data: { name: 'New name', document: rule.document, expectedRuleVersion: 4 },
    });
  });
});
