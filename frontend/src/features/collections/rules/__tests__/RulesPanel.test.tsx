import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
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
  rules: [] as unknown[],
  isLoading: false,
  backfill: vi.fn(),
  deleteRule: vi.fn(),
}));

vi.mock('../../api', () => ({
  useCollectionRules: () => ({ data: m.rules, isLoading: m.isLoading, isError: false }),
  useBackfillRule: () => ({ mutate: m.backfill, isPending: false }),
  useDeleteRule: () => ({ mutate: m.deleteRule, isPending: false }),
}));

vi.mock('../RuleEditor', () => ({
  RuleEditor: ({ rule, onCancel }: { rule?: { ruleId: string }; onCancel: () => void }) => (
    <div data-testid="editor-stub" data-rule={rule?.ruleId ?? 'new'}>
      <button onClick={onCancel}>cancel-editor</button>
    </div>
  ),
}));

import type { CollectionRule, RuleState } from '../../types';
import { RulesPanel } from '../RulesPanel';

function rule(state: RuleState, overrides: Partial<CollectionRule> = {}): CollectionRule {
  return {
    ruleId: `r-${state}`,
    collectionId: 'c-1',
    name: `Rule ${state}`,
    document: { schemaVersion: 1, target: 'asset', match: { op: 'and', clauses: [] } },
    ruleVersion: 2,
    state,
    lastBackfill: null,
    createdAt: '2026-01-01T00:00:00Z',
    createdBy: 'u-1',
    updatedAt: '2026-01-01T00:00:00Z',
    updatedBy: 'u-1',
    ...overrides,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  m.rules = [];
  m.isLoading = false;
});

describe('RulesPanel', () => {
  it('shows a badge per state with the last backfill time and count', () => {
    m.rules = [
      rule('pending'),
      rule('backfilling', { progress: { job: 'sweep', processed: 40, removed: 0, kept: 0 } }),
      rule('ready', {
        lastBackfill: { backfillId: 'b-1', hitCount: 12, completedAt: '2026-02-03T10:00:00Z' },
      }),
      rule('failed', { error: 'search unavailable' }),
    ];
    render(<RulesPanel collectionId="c-1" />);

    const rows = screen.getAllByTestId('rule-row');
    expect(rows.map((r) => within(r).getByTestId('rule-state').dataset.state)).toEqual([
      'pending',
      'backfilling',
      'ready',
      'failed',
    ]);
    expect(within(rows[2]).getByTestId('rule-meta')).toHaveTextContent(
      /RULES\.LAST_BACKFILL .* 12/
    );
    expect(within(rows[0]).getByTestId('rule-meta')).toHaveTextContent('RULES.NEVER_BACKFILLED');
    expect(within(rows[1]).getByTestId('rule-meta')).toHaveTextContent('RULES.PROGRESS 40');
    expect(within(rows[3]).getByTestId('rule-error')).toHaveTextContent('search unavailable');
  });

  it('retries a failed rule and syncs a ready one; a running rule cannot be synced', async () => {
    m.rules = [rule('failed'), rule('ready'), rule('backfilling')];
    const user = userEvent.setup();
    render(<RulesPanel collectionId="c-1" />);
    const [failed, ready, running] = screen.getAllByTestId('rule-row');

    expect(within(failed).getByTestId('rule-sync')).toHaveTextContent('RULES.RETRY');
    expect(within(ready).getByTestId('rule-sync')).toHaveTextContent('SMART.SYNC_NOW');
    expect(within(running).getByTestId('rule-sync')).toBeDisabled();

    await user.click(within(failed).getByTestId('rule-sync'));
    expect(m.backfill).toHaveBeenCalledWith(
      { collectionId: 'c-1', ruleId: 'r-failed' },
      expect.anything()
    );
    await user.click(within(ready).getByTestId('rule-sync'));
    expect(m.backfill).toHaveBeenLastCalledWith(
      { collectionId: 'c-1', ruleId: 'r-ready' },
      expect.anything()
    );
  });

  it.each([
    ['keep', 'rule-delete-keep'],
    ['remove', 'rule-delete-remove'],
  ])('deletes a rule and %s its items', async (items, choiceId) => {
    m.rules = [rule('ready')];
    const user = userEvent.setup();
    render(<RulesPanel collectionId="c-1" />);

    await user.click(screen.getByTestId('rule-remove'));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/RULES\.DELETE\.TITLE/)).toBeVisible();
    await user.click(within(dialog).getByTestId(choiceId));
    await user.click(within(dialog).getByTestId('rule-delete-confirm'));

    expect(m.deleteRule).toHaveBeenCalledWith(
      { collectionId: 'c-1', ruleId: 'r-ready', items },
      expect.anything()
    );
  });

  it('does not offer changes on a rule that is being deleted', () => {
    m.rules = [rule('deleting')];
    render(<RulesPanel collectionId="c-1" />);
    expect(screen.getByTestId('rule-sync')).toBeDisabled();
    expect(screen.getByTestId('rule-edit')).toBeDisabled();
    expect(screen.getByTestId('rule-remove')).toBeDisabled();
  });

  it('opens the editor to create and to edit, and returns to the list', async () => {
    m.rules = [rule('ready')];
    const user = userEvent.setup();
    render(<RulesPanel collectionId="c-1" />);

    await user.click(screen.getByTestId('rule-new'));
    expect(screen.getByTestId('editor-stub')).toHaveAttribute('data-rule', 'new');
    await user.click(screen.getByText('cancel-editor'));

    await user.click(screen.getByTestId('rule-edit'));
    expect(screen.getByTestId('editor-stub')).toHaveAttribute('data-rule', 'r-ready');
    await user.click(screen.getByText('cancel-editor'));
    expect(screen.getByTestId('rules-panel')).toBeInTheDocument();
  });

  it('disables New at the rule limit and says why', () => {
    m.rules = Array.from({ length: 20 }, (_, i) => rule('ready', { ruleId: `r-${i}` }));
    render(<RulesPanel collectionId="c-1" />);
    expect(screen.getByTestId('rule-new')).toBeDisabled();
    expect(screen.getByTestId('rule-limit-note')).toHaveTextContent('RULES.LIMIT_REACHED');
  });

  it('is read only without the write permission', () => {
    m.rules = [rule('ready')];
    render(<RulesPanel collectionId="c-1" canEdit={false} />);
    expect(screen.getByTestId('rule-state')).toBeInTheDocument();
    for (const id of ['rule-new', 'rule-sync', 'rule-edit', 'rule-remove']) {
      expect(screen.queryByTestId(id)).not.toBeInTheDocument();
    }
  });

  it('tells the user to fix or delete a rule whose fields were removed, and offers no retry', () => {
    m.rules = [
      rule('failed', {
        failureReason: 'FIELD_REMOVED',
        failedFields: ['media_type', 'media_format'],
      }),
    ];
    render(<RulesPanel collectionId="c-1" />);

    const row = screen.getByTestId('rule-row');
    expect(within(row).getByTestId('rule-error')).toHaveTextContent(
      'RULES.FIELD_REMOVED media_type, media_format'
    );
    expect(within(row).getByTestId('rule-sync')).toBeDisabled();
    expect(within(row).getByTestId('rule-edit')).toBeEnabled();
    expect(within(row).getByTestId('rule-remove')).toBeEnabled();
  });
});
