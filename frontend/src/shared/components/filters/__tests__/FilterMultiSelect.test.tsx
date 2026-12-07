/**
 * `FilterMultiSelect` (and through it `FilterCheckboxList`) — neither had tests.
 *
 * Ported up from `features/templates/__tests__/FacetFilterBar.test.tsx`, whose
 * component this pair replaced. The assertions that survived the move are the ones
 * about the OPTIONS rather than about that feature's axis union, which is exactly
 * the split `FilterCheckboxList` was extracted along:
 *
 * - a count is folded INTO the option's accessible name, not left as a stray number
 *   beside it, because a number in its own text node is read separately or skipped;
 * - the option list is a named group, so options are announced inside "Category"
 *   instead of as a flat list of words;
 * - the trigger reports how many values are selected, because the values themselves
 *   are hidden inside a closed popover;
 * - selection is the GROUP's set, so a change emits the whole set rather than one
 *   value — the caller replaces an axis, it does not accumulate.
 */
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

const TRANSLATIONS: Record<string, string> = {
  'FILTERS.OPTION_WITH_COUNT': '{{value}}, {{amount}}',
  'FILTERS.AXIS_WITH_COUNT': '{{axis}}, {{amount}} selected',
  'FILTERS.SELECTED_COUNT': '{{amount}} selected',
  'FILTERS.NO_OPTIONS': 'No values available yet',
  'FILTERS.NO_MATCHES': 'No values match your search',
  'FILTERS.SEARCH_AXIS': 'Search {{axis}}',
  'FILTERS.ANY': 'Any',
};

const mockT = (key: string, options?: Record<string, unknown>) => {
  const raw = TRANSLATIONS[key] ?? (options?.defaultValue as string) ?? key;
  return raw.replace(/\{\{(\w+)\}\}/g, (_m, name: string) => String(options?.[name] ?? ''));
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

import { FilterMultiSelect } from '../FilterMultiSelect';
import type { FilterOption } from '../FilterCheckboxList';

const OPTIONS: FilterOption[] = [
  { value: 'ontology', count: 16 },
  { value: 'review-suite', count: 6 },
];

function renderAxis(over: Partial<Parameters<typeof FilterMultiSelect>[0]> = {}) {
  const props = {
    label: 'Category',
    options: OPTIONS,
    value: [] as string[],
    onChange: vi.fn(),
    ...over,
  };
  render(<FilterMultiSelect {...props} />);
  return props;
}

describe('FilterMultiSelect', () => {
  it('makes each option count part of its accessible name', async () => {
    const user = userEvent.setup();
    renderAxis();

    await user.click(screen.getByRole('button', { name: 'Category' }));

    // One label, not a label with a number beside it.
    expect(screen.getByRole('checkbox', { name: 'ontology, 16' })).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: 'review-suite, 6' })).toBeInTheDocument();
  });

  it('leaves a countless option named by its value alone', async () => {
    const user = userEvent.setup();
    renderAxis({ options: [{ value: 'slack' }] });

    await user.click(screen.getByRole('button', { name: 'Category' }));
    expect(screen.getByRole('checkbox', { name: 'slack' })).toBeInTheDocument();
  });

  it('prefers an explicit option label over its raw value', async () => {
    const user = userEvent.setup();
    renderAxis({ options: [{ value: 'region_blocked', label: 'Region restricted', count: 2 }] });

    await user.click(screen.getByRole('button', { name: 'Category' }));
    expect(screen.getByRole('checkbox', { name: 'Region restricted, 2' })).toBeInTheDocument();
  });

  it('names the axis group so options are not heard as a flat list', async () => {
    const user = userEvent.setup();
    renderAxis();

    await user.click(screen.getByRole('button', { name: 'Category' }));

    const group = screen.getByRole('group', { name: 'Category' });
    expect(within(group).getByRole('checkbox', { name: 'ontology, 16' })).toBeInTheDocument();
  });

  it('reports the selected count on the trigger, where the values are hidden', () => {
    renderAxis({ value: ['ontology', 'review-suite'] });
    expect(screen.getByRole('button', { name: 'Category, 2 selected' })).toBeInTheDocument();
  });

  it('keeps a bare axis name while nothing is selected', () => {
    renderAxis();
    expect(screen.getByRole('button', { name: 'Category' })).toBeInTheDocument();
  });

  it('replaces the whole axis selection rather than emitting one value', async () => {
    const user = userEvent.setup();
    const props = renderAxis({ value: ['ontology'] });

    await user.click(screen.getByRole('button', { name: 'Category, 1 selected' }));
    await user.click(screen.getByRole('checkbox', { name: 'review-suite, 6' }));

    // OR within the group is the group's own set, so the callback carries the set.
    expect(props.onChange).toHaveBeenCalledWith(['ontology', 'review-suite']);
  });

  it('says an axis has no values rather than opening an empty panel', async () => {
    const user = userEvent.setup();
    renderAxis({ options: [] });

    await user.click(screen.getByRole('button', { name: 'Category' }));
    expect(screen.getByText('No values available yet')).toBeInTheDocument();
  });

  it('summarises a single selection as the value itself in field presentation', () => {
    renderAxis({ presentation: 'field', value: ['ontology'] });
    // "ontology" reads better than "1 selected" when there is room for it.
    expect(screen.getByText('ontology')).toBeInTheDocument();
  });

  it('falls back to the shared "any" phrase when a field has no selection', () => {
    renderAxis({ presentation: 'field', value: [] });
    expect(screen.getByText('Any')).toBeInTheDocument();
  });

  it('notifies the caller when the option list is revealed', async () => {
    // Server-populated axes need a moment to refresh that is not disruptive: while the
    // panel is open, re-counting moves options under the pointer, and on a timer it can
    // happen at any moment. Opening is both.
    const onOpen = vi.fn();
    const user = userEvent.setup();
    renderAxis({ onOpen });

    expect(onOpen).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Category' }));
    expect(onOpen).toHaveBeenCalledTimes(1);
  });

  it('does not fire the open notification on close', async () => {
    const onOpen = vi.fn();
    const user = userEvent.setup();
    renderAxis({ onOpen });

    await user.click(screen.getByRole('button', { name: 'Category' }));
    await user.keyboard('{Escape}');
    // One reveal, one call — a close is not a reveal, and a refresh there would be spent
    // on options nobody is looking at.
    expect(onOpen).toHaveBeenCalledTimes(1);
  });
});

/**
 * The search box, added for axes whose value space is open-ended — the pipelines that
 * appear in execution history, where a tenant has tens of them and a flat checkbox
 * list cannot be scanned.
 *
 * Two properties carry the weight here. It must not appear on a short list, where it
 * would cost a row of height to solve a problem that does not exist; and filtering
 * what is RENDERED must never disturb what is SELECTED, because the selection is the
 * thing the user would lose.
 */
describe('FilterMultiSelect search', () => {
  /** Longer than the threshold, so the box appears. */
  const MANY: FilterOption[] = Array.from({ length: 12 }, (_, i) => ({
    value: `pipe-${i}`,
    label: i === 0 ? 'Ingest video' : `Pipeline ${i}`,
    count: i + 1,
  }));

  async function openSearchable(over: Partial<Parameters<typeof FilterMultiSelect>[0]> = {}) {
    const user = userEvent.setup();
    const props = renderAxis({ label: 'Pipeline', options: MANY, searchable: true, ...over });
    const triggerName = (over.value as string[] | undefined)?.length
      ? `Pipeline, ${(over.value as string[]).length} selected`
      : 'Pipeline';
    await user.click(screen.getByRole('button', { name: triggerName }));
    return { user, props };
  }

  it('offers a search box once the list is long enough to scroll', async () => {
    await openSearchable();
    expect(screen.getByRole('searchbox', { name: 'Search Pipeline' })).toBeInTheDocument();
  });

  it('omits the box on a list short enough to read at a glance', async () => {
    const user = userEvent.setup();
    renderAxis({ label: 'Pipeline', options: OPTIONS, searchable: true });

    await user.click(screen.getByRole('button', { name: 'Pipeline' }));
    // Two options: the box would cost height and save nothing.
    expect(screen.queryByRole('searchbox')).not.toBeInTheDocument();
  });

  it('leaves a non-searchable axis alone however long it gets', async () => {
    const user = userEvent.setup();
    renderAxis({ label: 'Pipeline', options: MANY });

    await user.click(screen.getByRole('button', { name: 'Pipeline' }));
    expect(screen.queryByRole('searchbox')).not.toBeInTheDocument();
  });

  it('narrows the options to those matching what was typed', async () => {
    const { user } = await openSearchable();

    await user.type(screen.getByRole('searchbox', { name: 'Search Pipeline' }), 'ingest');

    expect(screen.getByRole('checkbox', { name: 'Ingest video, 1' })).toBeInTheDocument();
    expect(screen.queryByRole('checkbox', { name: 'Pipeline 3, 4' })).not.toBeInTheDocument();
  });

  it('matches case-insensitively, since a pipeline name is prose', async () => {
    const { user } = await openSearchable();

    await user.type(screen.getByRole('searchbox', { name: 'Search Pipeline' }), 'INGEST');
    expect(screen.getByRole('checkbox', { name: 'Ingest video, 1' })).toBeInTheDocument();
  });

  it('matches the visible label, not the underlying value', async () => {
    // Searching "pipe-4" would surface a row whose text says "Pipeline 4"; matching the
    // id would produce a result set the screen cannot explain.
    const { user } = await openSearchable();

    await user.type(screen.getByRole('searchbox', { name: 'Search Pipeline' }), 'pipe-4');
    expect(screen.getByText('No values match your search')).toBeInTheDocument();
  });

  it('distinguishes "nothing matches" from "this axis has no values"', async () => {
    const { user } = await openSearchable();

    await user.type(screen.getByRole('searchbox', { name: 'Search Pipeline' }), 'zzz');
    // The axis HAS values; they just do not match. Reporting the empty-axis phrase
    // here would point the user at the data instead of at their query.
    expect(screen.getByText('No values match your search')).toBeInTheDocument();
    expect(screen.queryByText('No values available yet')).not.toBeInTheDocument();
  });

  it('announces the emptied list, rather than only showing it', async () => {
    const { user } = await openSearchable();

    await user.type(screen.getByRole('searchbox', { name: 'Search Pipeline' }), 'zzz');
    // The options vanish in response to typing. Without a live region a screen-reader
    // user gets no signal that their query matched nothing rather than that the
    // control broke.
    expect(screen.getByRole('status')).toHaveTextContent('No values match your search');
  });

  it('keeps a selection that the current query hides', async () => {
    const { user, props } = await openSearchable({ value: ['pipe-3'] });
    const box = screen.getByRole('searchbox', { name: 'Search Pipeline' });

    await user.type(box, 'ingest');
    // Filtered out of view, but nothing asked for it to be deselected.
    expect(screen.queryByRole('checkbox', { name: 'Pipeline 3, 4' })).not.toBeInTheDocument();
    expect(props.onChange).not.toHaveBeenCalled();

    // Clearing the query brings it back still checked, which is the claim that
    // matters: narrowing what is RENDERED never touches what is SELECTED.
    await user.clear(box);
    expect(screen.getByRole('checkbox', { name: 'Pipeline 3, 4' })).toBeChecked();
  });

  it('adds to a hidden selection rather than replacing it', async () => {
    const { user, props } = await openSearchable({ value: ['pipe-3'] });

    await user.type(screen.getByRole('searchbox', { name: 'Search Pipeline' }), 'ingest');
    await user.click(screen.getByRole('checkbox', { name: 'Ingest video, 1' }));

    // The out-of-view selection survives: losing it would be a silent data change the
    // user could not see happen.
    expect(props.onChange).toHaveBeenCalledWith(['pipe-3', 'pipe-0']);
  });
});
