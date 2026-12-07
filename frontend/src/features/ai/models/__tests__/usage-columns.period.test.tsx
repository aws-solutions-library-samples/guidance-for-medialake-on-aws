/**
 * The monthly spend period column.
 *
 * The column used to render the backend's raw aggregate key — "2026-08" — in every
 * language. That was a deliberate choice with recorded reasoning (the key IS the
 * aggregate's identity, it sorts correctly as text, and a localised month name
 * stops matching the period a support question refers to), but it left a French
 * user reading a database key while every other date on screen goes through the
 * locale-aware helpers.
 *
 * The fix keeps both properties instead of trading one for the other: the localised
 * month is the cell text, the raw key is on `title`, and sorting stays on the key.
 * That last part is the one worth a test — sorting the localised label would order
 * alphabetically by month name.
 */

import { describe, it, expect, afterEach } from 'vitest';
import i18n from '@/i18n/i18n';
import { buildPeriodColumns, formatPeriodLabel } from '../components/usage-columns';

const t = (key: string) => key;

afterEach(async () => {
  await i18n.changeLanguage('en');
});

describe('formatPeriodLabel', () => {
  it('renders a localised month in English', () => {
    expect(formatPeriodLabel('2026-08')).toBe('August 2026');
  });

  it('renders a localised month in French', async () => {
    await i18n.changeLanguage('fr');
    // The whole point of the ticket: a French user should not read "2026-08".
    expect(formatPeriodLabel('2026-08')).toBe('août 2026');
  });

  it('reads the period as UTC, so it cannot name the previous month', () => {
    // `new Date('2026-08-01')` is LOCAL midnight in a browser; west of UTC that
    // lands on 31 July and the cell would say "July 2026" for an August aggregate.
    expect(formatPeriodLabel('2026-01')).toBe('January 2026');
    expect(formatPeriodLabel('2026-12')).toBe('December 2026');
  });

  it('returns a malformed period unchanged rather than "Invalid Date"', () => {
    // The key is still useful to whoever has to chase a bad aggregate.
    expect(formatPeriodLabel('not-a-period')).toBe('not-a-period');
    expect(formatPeriodLabel('2026-13')).toBe('2026-13');
    expect(formatPeriodLabel('2026-00')).toBe('2026-00');
    expect(formatPeriodLabel('2026-8')).toBe('2026-8');
    expect(formatPeriodLabel('')).toBe('');
  });
});

describe('the period column', () => {
  const periodColumn = () => {
    const column = buildPeriodColumns(t).find((c) => c.id === 'period');
    if (!column) throw new Error('no period column');
    return column;
  };

  it('sorts on the raw key, not the localised label', () => {
    // The assertion the ticket asked for. Sorted by the accessor the grid uses,
    // these order chronologically; sorted by their English labels they would read
    // April, August, December, January — alphabetical, and wrong.
    const column = periodColumn();
    expect('accessorKey' in column && column.accessorKey).toBe('period');
    // And no accessorFn, which would take precedence and could return the label.
    expect('accessorFn' in column).toBe(false);

    const keys = ['2026-01', '2026-04', '2026-08', '2026-12'];
    expect([...keys].sort()).toEqual(keys);

    const labels = keys.map(formatPeriodLabel);
    expect([...labels].sort()).not.toEqual(labels);
  });

  it('keeps the raw key reachable on hover', () => {
    // It is the aggregate's identity — what a support question names and what an
    // Athena cross-check is keyed by.
    const cell = periodColumn().cell;
    if (typeof cell !== 'function') throw new Error('period cell is not a renderer');
    const rendered = cell({ row: { original: { period: '2026-08' } } } as never) as {
      props: { title: string; children: string };
    };
    expect(rendered.props.title).toBe('2026-08');
    expect(rendered.props.children).toBe('August 2026');
  });
});
