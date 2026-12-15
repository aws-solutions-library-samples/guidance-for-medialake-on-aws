/**
 * adjacentRuns / legendEntries — Unit Tests.
 *
 * The one subtle case is a neighbour that has not been loaded yet: the last row
 * of a page has no older neighbour IN THE PAGE, which is not the same as having
 * none. Reading it as "this is the oldest run" would hide a button that works.
 */

import { describe, expect, it } from 'vitest';
import { adjacentRuns } from '../adjacentRuns';
import { legendEntries } from '../runLegend';

const run = (executionId: string) => ({ executionId });
// Newest first, as the run list is read.
const RUNS = [run('e5'), run('e4'), run('e3'), run('e2'), run('e1')];

describe('adjacentRuns', () => {
  it('finds the run started just before and just after', () => {
    const result = adjacentRuns(RUNS, 'e3', false);
    expect(result.older?.executionId).toBe('e2');
    expect(result.newer?.executionId).toBe('e4');
    expect(result.located).toBe(true);
  });

  it('has no newer run for the newest, and no older one for the oldest', () => {
    expect(adjacentRuns(RUNS, 'e5', false).newer).toBeUndefined();
    expect(adjacentRuns(RUNS, 'e5', false).older?.executionId).toBe('e4');
    expect(adjacentRuns(RUNS, 'e1', false).older).toBeUndefined();
    expect(adjacentRuns(RUNS, 'e1', false).newer?.executionId).toBe('e2');
  });

  it('is sure the oldest run is the oldest only when nothing more can be loaded', () => {
    expect(adjacentRuns(RUNS, 'e1', false).olderUnknown).toBe(false);
    // Same row, but another page exists: an older run may be there.
    expect(adjacentRuns(RUNS, 'e1', true).olderUnknown).toBe(true);
  });

  it('is not unsure about an older run it can see', () => {
    expect(adjacentRuns(RUNS, 'e3', true).olderUnknown).toBe(false);
  });

  it('reports a run that is not in the loaded pages, and asks for more if there are any', () => {
    expect(adjacentRuns(RUNS, 'missing', true)).toMatchObject({
      located: false,
      olderUnknown: true,
    });
    expect(adjacentRuns(RUNS, 'missing', false)).toMatchObject({
      located: false,
      olderUnknown: false,
    });
  });

  it('copes with an empty list', () => {
    expect(adjacentRuns([], 'e1', false)).toEqual({ located: false, olderUnknown: false });
  });
});

describe('legendEntries', () => {
  it('is empty for a clean run, which needs no legend', () => {
    expect(legendEntries(['succeeded', 'succeeded', 'pending', undefined])).toEqual([]);
  });

  it('lists only the outcomes the run shows, in a fixed order', () => {
    expect(
      legendEntries(['aborted', 'succeeded', 'failed', 'aborted', 'skipped']).map((e) => e.status)
    ).toEqual(['failed', 'aborted', 'skipped']);
  });

  it('explains each with its own sentence key', () => {
    expect(legendEntries(['timed_out', 'reused'])).toEqual([
      { status: 'timed_out', meaningKey: 'TIMED_OUT' },
      { status: 'reused', meaningKey: 'REUSED' },
    ]);
  });
});
