/**
 * `launchRefusalKey` — the four sentences, one per row.
 *
 * Only the 403 branch was exercised, and only through the renderer, which meant three of the
 * four classifications were unreachable by any test. They are not interchangeable: each one
 * gives a reader a DIFFERENT next step ("ask an administrator" / "an admin must check" / "it
 * is not deployed" / "try again"), and a mis-classification is a wrong instruction rather
 * than a cosmetic slip.
 *
 * The `ApiError` instances come from the shared `apiError` fixture, which exists precisely
 * because `ApiError.isApiError` checks the PROTOTYPE: a duck-typed `{status: 403}` satisfies
 * TypeScript and fails that guard, so every row here would collapse to `FAILED` and the table
 * would look correct while proving nothing.
 */

import { describe, expect, it } from 'vitest';
import { LAUNCH_REFUSAL, launchRefusalKey } from '../workflowLaunch';
import { apiError } from '../../view-renderer/__tests__/viewFixtures';

describe('launchRefusalKey', () => {
  it.each([
    // Not permitted on THIS pipeline. The gap the offer cannot see: `pipelines:execute` is
    // coarser than the per-pipeline `trigger` grant, so this is the refusal most likely to
    // reach somebody who did nothing wrong.
    [401, LAUNCH_REFUSAL.FORBIDDEN],
    [403, LAUNCH_REFUSAL.FORBIDDEN],
    // The pipelines domain does not have it. A deletion this plane never heard about, so a
    // refresh WILL offer it again — which is why the copy must not promise otherwise.
    [404, LAUNCH_REFUSAL.NOT_FOUND],
    // It exists and may be run, but not right now: the route's DEPLOYED / state-machine
    // checks raise `BadRequestError`.
    [400, LAUNCH_REFUSAL.NOT_RUNNABLE],
    [409, LAUNCH_REFUSAL.NOT_RUNNABLE],
    // Everything else is honestly unclassified.
    [500, LAUNCH_REFUSAL.FAILED],
    [503, LAUNCH_REFUSAL.FAILED],
    [429, LAUNCH_REFUSAL.FAILED],
  ])('classifies HTTP %i as %s', (status, expected) => {
    expect(launchRefusalKey(apiError(status))).toBe(expected);
  });

  /**
   * A network drop, an abort, a thrown `TypeError` — we do not know which of the three
   * named refusals it was, and guessing would tell somebody their permissions are wrong
   * when their wifi dropped.
   */
  it.each([
    ['a plain Error', new Error('network down')],
    ['a string', 'boom'],
    ['null', null],
    ['undefined', undefined],
    ['a duck-typed lookalike', { status: 403, code: 'FORBIDDEN' }],
  ])('classifies %s as FAILED', (_label, error) => {
    expect(launchRefusalKey(error)).toBe(LAUNCH_REFUSAL.FAILED);
  });

  /**
   * The duck-typed row above is the one that would have hidden a real defect: it looks like
   * a 403 and is deliberately NOT treated as one, because `isApiError` is a prototype check.
   * Stated separately so the reason survives a future "simplify the guard".
   */
  it('does not classify on a bare status field', () => {
    expect(launchRefusalKey({ status: 404 })).toBe(LAUNCH_REFUSAL.FAILED);
    expect(launchRefusalKey(apiError(404))).toBe(LAUNCH_REFUSAL.NOT_FOUND);
  });

  it('covers every member of LAUNCH_REFUSAL', () => {
    const produced = new Set(
      [401, 403, 404, 400, 409, 500].map((status) => launchRefusalKey(apiError(status)))
    );
    expect(produced).toEqual(new Set(Object.values(LAUNCH_REFUSAL)));
  });
});
