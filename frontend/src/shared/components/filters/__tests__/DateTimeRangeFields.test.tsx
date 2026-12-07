/**
 * The shared from/to range control.
 *
 * These assert the JUDGEMENTS the component encodes, not the markup: that a one-sided
 * range is legitimate, that an inverted one is not, and that the string contract the
 * query layer depends on survives a round trip through React Aria's date objects.
 *
 * The control is deliberately NOT a native `<input type="datetime-local">`. That opens a
 * calendar which is browser chrome — proven with Playwright to add zero DOM nodes — so
 * it can never take app tokens. RAC renders the calendar as real elements instead.
 *
 * It is also deliberately TWO single-value pickers rather than one RAC range picker:
 * the range picker renders both ends inline in one group, which is roughly twice as
 * wide as a normal field and gives no way to attach a time to a specific end.
 */

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { DateTimeRangeFields } from '../DateTimeRangeFields';
import { isInvertedRange } from '../date-range';
import { formatLocalDateTime, parseLocalDateTime } from '../date-range-value';

describe('isInvertedRange', () => {
  it('is false unless BOTH bounds are set', () => {
    // A one-sided range is a real question ("everything since the incident"), so it
    // must never be reported as an error.
    expect(isInvertedRange({})).toBe(false);
    expect(isInvertedRange({ from: '2026-06-14T09:00' })).toBe(false);
    expect(isInvertedRange({ to: '2026-06-14T09:00' })).toBe(false);
  });

  it('is true when the end precedes the start', () => {
    expect(isInvertedRange({ from: '2026-06-14T17:00', to: '2026-06-14T09:00' })).toBe(true);
  });

  it('is false for a well-ordered or equal range', () => {
    expect(isInvertedRange({ from: '2026-06-14T09:00', to: '2026-06-14T17:00' })).toBe(false);
    expect(isInvertedRange({ from: '2026-06-14T09:00', to: '2026-06-14T09:00' })).toBe(false);
  });

  it('is false for an unparseable value rather than guessing', () => {
    expect(isInvertedRange({ from: 'not-a-date', to: '2026-06-14T09:00' })).toBe(false);
  });
});

describe('value conversion', () => {
  it('round-trips one bound at minute precision', () => {
    // Each end converts independently now, which is what lets a one-sided range still
    // draw a selection instead of showing nothing.
    const parsed = parseLocalDateTime('2026-06-14T17:30');
    expect(parsed).not.toBeNull();
    expect(formatLocalDateTime(parsed!)).toBe('2026-06-14T17:30');
  });

  it('swallows unparseable input instead of throwing during render', () => {
    // `parseDateTime` throws rather than returning null, and a half-typed value is
    // completely normal in a segmented field.
    expect(parseLocalDateTime('garbage')).toBeNull();
    expect(parseLocalDateTime('2026-13-45T99:99')).toBeNull();
    expect(parseLocalDateTime(undefined)).toBeNull();
    expect(parseLocalDateTime('')).toBeNull();
  });

  it('rejects a zoned value, which would mean a different instant than is displayed', () => {
    // The contract is local time. Accepting an offset here would silently shift the
    // value away from what the segments show.
    expect(parseLocalDateTime('2026-06-14T09:00Z')).toBeNull();
    expect(parseLocalDateTime('2026-06-14T09:00+02:00')).toBeNull();
  });

  it('drops seconds so equal instants compare equal as strings', () => {
    const parsed = parseLocalDateTime('2026-06-14T09:00:45');
    expect(parsed).not.toBeNull();
    expect(formatLocalDateTime(parsed!)).toBe('2026-06-14T09:00');
  });
});

describe('DateTimeRangeFields', () => {
  it('keeps the native datetime input unreachable, as a form shim only', () => {
    const { container } = render(<DateTimeRangeFields value={{}} onChange={vi.fn()} />);
    // RAC does render a native `datetime-local`, but only as a hidden shim for form
    // submission and autofill: clipped to 1px, `aria-hidden`, and `tabindex="-1"`. That
    // matters because it is the browser's calendar — proven with Playwright to add zero
    // DOM nodes — that no stylesheet can reach. A user can never open it.
    const native = container.querySelectorAll('input[type="datetime-local"]');
    expect(native).toHaveLength(2); // one per bound
    for (const input of native) {
      expect(input).toHaveAttribute('tabindex', '-1');
      expect(input.closest('[aria-hidden="true"]')).not.toBeNull();
    }
    // The control the user actually operates is RAC's segments — both ends, date + time.
    expect(screen.getAllByRole('spinbutton').length).toBeGreaterThan(2);
  });

  it('stacks the two bounds as separately labelled fields', () => {
    // Vertical, one per row: the inline range picker was about twice the width of a
    // normal field, which does not fit in a filter popover.
    render(<DateTimeRangeFields value={{}} onChange={vi.fn()} />);
    expect(screen.getByRole('group', { name: 'From' })).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'To' })).toBeInTheDocument();
    // Two calendars, one per bound — which is what makes a per-end time possible.
    expect(screen.getAllByRole('button')).toHaveLength(2);
  });

  it('opens a calendar built from real DOM, on app tokens', async () => {
    render(<DateTimeRangeFields value={{}} onChange={vi.fn()} />);
    const [fromTrigger] = screen.getAllByRole('button');
    await userEvent.click(fromTrigger);

    // A grid in the document is the thing the native control could never give us:
    // its popup added zero nodes and was unreachable by CSS.
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('grid')).toBeInTheDocument();
  });

  it('offers HH:MM inside the popup, not only in the text segments', async () => {
    // Someone who came here to click a date should not have to discover the segments
    // to set an hour.
    render(<DateTimeRangeFields value={{}} onChange={vi.fn()} />);
    await userEvent.click(screen.getAllByRole('button')[0]);

    const dialog = await screen.findByRole('dialog');
    // Segments carry their field's name, so an hour segment inside the popup is
    // unambiguously the popup's own time control.
    expect(within(dialog).getByRole('spinbutton', { name: /hour, Time/i })).toBeInTheDocument();
    expect(within(dialog).getByRole('spinbutton', { name: /minute, Time/i })).toBeInTheDocument();
  });

  it('hints when neither bound is set, without calling it an error', () => {
    render(<DateTimeRangeFields value={{}} onChange={vi.fn()} />);
    expect(screen.getByText(/set a start, an end, or both/i)).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('stays quiet for a valid one-sided range', () => {
    render(<DateTimeRangeFields value={{ from: '2026-06-14T09:00' }} onChange={vi.fn()} />);
    expect(screen.queryByText(/set a start, an end, or both/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('flags an inverted range, which would otherwise look like "no results"', () => {
    render(
      <DateTimeRangeFields
        value={{ from: '2026-06-14T17:00', to: '2026-06-14T09:00' }}
        onChange={vi.fn()}
      />
    );
    expect(screen.getByRole('alert')).toHaveTextContent(/end is before the start/i);
  });

  it('reports edits back in the string contract the query layer expects', async () => {
    const onChange = vi.fn();
    render(
      <DateTimeRangeFields
        value={{ from: '2026-06-14T09:00', to: '2026-06-14T17:00' }}
        onChange={onChange}
      />
    );
    // Nudge the first segment; the exact value does not matter, the SHAPE does.
    const [firstSegment] = screen.getAllByRole('spinbutton');
    firstSegment.focus();
    await userEvent.keyboard('{ArrowUp}');

    expect(onChange).toHaveBeenCalled();
    const emitted = onChange.mock.calls[onChange.mock.calls.length - 1][0];
    // Still `datetime-local` strings — swapping the control must not leak RAC's date
    // objects into the feature or its query key.
    expect(typeof emitted.from).toBe('string');
    expect(emitted.from).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/);
    // The untouched bound must survive; each picker only owns its own end.
    expect(emitted.to).toBe('2026-06-14T17:00');
  });

  it('picking a date on one end leaves the other alone', async () => {
    const onChange = vi.fn();
    render(
      <DateTimeRangeFields
        value={{ from: '2026-06-14T09:00', to: '2026-06-20T17:00' }}
        onChange={onChange}
      />
    );
    // Second trigger is the `to` bound.
    await userEvent.click(screen.getAllByRole('button')[1]);
    const dialog = await screen.findByRole('dialog');
    await userEvent.click(within(dialog).getByRole('button', { name: /June 25, 2026/ }));

    const emitted = onChange.mock.calls[onChange.mock.calls.length - 1][0];
    expect(emitted.from).toBe('2026-06-14T09:00');
    expect(emitted.to).toMatch(/^2026-06-25T/);
  });
});
