import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

const m = vi.hoisted(() => ({ search: vi.fn(), panel: vi.fn() }));

vi.mock('@/features/search', () => ({
  useContentSearch: (...args: unknown[]) => m.search(...args),
  SearchFacetPanel: (props: Record<string, unknown>) => {
    m.panel(props);
    const p = props as {
      facets: Record<string, unknown>;
      onToggleValue: (f: string, v: string) => void;
      onSetRange: (f: string, r: { min?: string; max?: string }) => void;
    };
    return (
      <div data-testid="panel" data-facets={Object.keys(p.facets).join(',')}>
        <button onClick={() => p.onToggleValue('media_type', 'video')}>toggle-video</button>
        <button onClick={() => p.onToggleValue('media_type', 'audio')}>toggle-audio</button>
        <button onClick={() => p.onSetRange('duration', { min: '5', max: '' })}>range</button>
      </div>
    );
  },
}));

import type { RuleDocument, RuleFieldCatalog } from '../../types';
import { RuleFacetPicker } from '../RuleFacetPicker';

const catalog: RuleFieldCatalog = {
  target: 'asset',
  schemaVersion: 1,
  limits: { maxDepth: 5, maxLeafClauses: 20 },
  fields: [
    { fieldId: 'media_type', type: 'keyword', operators: ['in', 'exists'] },
    { fieldId: 'duration', type: 'float', operators: ['range', 'exists'] },
  ],
};

const empty: RuleDocument = {
  schemaVersion: 1,
  target: 'asset',
  match: { op: 'and', clauses: [] },
};

const facets = {
  media_type: { control: 'multiselect', values: [{ value: 'video', count: 3 }] },
  duration: { control: 'range', range: { min: 0, max: 99 } },
  speaker: { control: 'multiselect', values: [{ value: 'ana', count: 1 }] },
};

function open(document: RuleDocument, onChange = vi.fn()) {
  m.search.mockReturnValue({
    data: { pages: [{ facets }] },
    isLoading: false,
    isError: false,
  });
  render(<RuleFacetPicker value={document} onChange={onChange} catalog={catalog} />);
  return { onChange, user: userEvent.setup() };
}

describe('RuleFacetPicker', () => {
  it('does not search until it is opened', () => {
    m.search.mockReturnValue({ data: undefined, isLoading: false, isError: false });
    render(<RuleFacetPicker value={empty} onChange={vi.fn()} catalog={catalog} />);
    expect(m.search).toHaveBeenCalled();
    expect(m.search.mock.calls.every((c) => (c[3] as { enabled: boolean }).enabled === false)).toBe(
      true
    );
    expect(screen.queryByTestId('panel')).not.toBeInTheDocument();
  });

  it('offers only facets that are fields of the rule catalog, scoped to the target', async () => {
    const { user } = open(empty);
    await user.click(screen.getByTestId('rule-facet-toggle'));
    expect(screen.getByTestId('panel')).toHaveAttribute('data-facets', 'media_type,duration');
    expect(m.search.mock.calls[m.search.mock.calls.length - 1][0]).toEqual({
      query: '',
      types: ['asset'],
    });
  });

  it('adds, extends and clears an in condition as values are ticked', async () => {
    const { user, onChange } = open(empty);
    await user.click(screen.getByTestId('rule-facet-toggle'));
    await user.click(screen.getByText('toggle-video'));
    expect(onChange).toHaveBeenLastCalledWith({
      ...empty,
      match: { op: 'and', clauses: [{ field: 'media_type', op: 'in', value: ['video'] }] },
    });
  });

  it('unticking the last value removes the condition', async () => {
    const withVideo: RuleDocument = {
      ...empty,
      match: { op: 'and', clauses: [{ field: 'media_type', op: 'in', value: ['video'] }] },
    };
    const { user, onChange } = open(withVideo);
    await user.click(screen.getByTestId('rule-facet-toggle'));
    await user.click(screen.getByText('toggle-video'));
    expect(onChange).toHaveBeenLastCalledWith(empty);
    await user.click(screen.getByText('toggle-audio'));
    expect(onChange).toHaveBeenLastCalledWith({
      ...empty,
      match: { op: 'and', clauses: [{ field: 'media_type', op: 'in', value: ['video', 'audio'] }] },
    });
  });

  it('writes a range condition with typed bounds', async () => {
    const { user, onChange } = open(empty);
    await user.click(screen.getByTestId('rule-facet-toggle'));
    await user.click(screen.getByText('range'));
    expect(onChange).toHaveBeenLastCalledWith({
      ...empty,
      match: { op: 'and', clauses: [{ field: 'duration', op: 'range', gte: 5 }] },
    });
  });
});
