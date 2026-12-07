/**
 * Segment-plane query keys, invalidation, and alias resolution.
 *
 * Two regressions are pinned here.
 *
 * **Invalidation breadth.** The 6-8 acceptance criterion is that the tab and the
 * player lanes share ONE query so any mutation refreshes both together. The
 * repoint mutation used to satisfy that by naming four keys explicitly, which is
 * correct exactly until a fifth key exists — and marker bars ARE that fifth key.
 * The failure mode of forgetting one is silent staleness on whichever surface
 * reads it, so this asserts the prefix relationship that makes coverage
 * automatic instead of remembered.
 *
 * **Candidate as opt-in.** `effectiveAlias`'s `production ?? candidate` fallback
 * meant a candidate-only lane rendered exactly like an approved one. In QC that
 * reads as "signed off" when nothing is.
 */
import { describe, it, expect } from 'vitest';
import { QueryClient } from '@tanstack/react-query';
import { segmentKeys, resolveLaneAlias, type LaneAliasVersions } from '../segments';
import { assetDetailKeys } from '../keys';

const ASSET = 'ast-1';

function summary(over: Partial<LaneAliasVersions> = {}): LaneAliasVersions {
  return { production: null, candidate: null, ...over };
}

describe('segmentKeys', () => {
  it('nests every key under one invalidation prefix', () => {
    // The property `invalidateSegmentPlane` relies on: TanStack matches by
    // prefix, so anything under `all` is refreshed by invalidating it.
    const all = segmentKeys.all(ASSET);
    const keys = [
      segmentKeys.bars(ASSET),
      segmentKeys.page(ASSET, 'audio.transcript', 'production'),
      segmentKeys.page(ASSET, 'audio.transcript', 'candidate'),
      segmentKeys.versions(ASSET, 'audio.transcript'),
      segmentKeys.diff(ASSET, 'audio.transcript', 1, 2),
    ];
    for (const key of keys) {
      expect(key.slice(0, all.length)).toEqual([...all]);
    }
  });

  it('sits under the asset detail key so an asset switch drops all of it', () => {
    expect(segmentKeys.all(ASSET).slice(0, assetDetailKeys.detail(ASSET).length)).toEqual([
      ...assetDetailKeys.detail(ASSET),
    ]);
  });

  it('separates the bars projection from a lane’s rows', () => {
    expect(segmentKeys.bars(ASSET)).not.toEqual(
      segmentKeys.page(ASSET, 'audio.transcript', 'production')
    );
  });

  it('scopes to the asset so one asset invalidation cannot touch another', () => {
    expect(segmentKeys.all('ast-2').slice(0, segmentKeys.all(ASSET).length)).not.toEqual([
      ...segmentKeys.all(ASSET),
    ]);
  });
});

describe('invalidating the segment plane', () => {
  /**
   * Uses a real QueryClient rather than a mock: the claim being tested is about
   * TanStack's own prefix matching, and a mocked client would only prove that
   * the code calls what it calls.
   */
  function seed() {
    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity } },
    });
    qc.setQueryData(segmentKeys.bars(ASSET), []);
    qc.setQueryData(segmentKeys.page(ASSET, 'audio.transcript', 'production'), { pages: [] });
    qc.setQueryData(segmentKeys.page(ASSET, 'audio.transcript', 'candidate'), { pages: [] });
    qc.setQueryData(segmentKeys.versions(ASSET, 'audio.transcript'), {});
    qc.setQueryData(segmentKeys.diff(ASSET, 'audio.transcript', 1, 2), {});
    return qc;
  }

  it('marks the MARKER BARS stale, not just a lane’s rows', async () => {
    // The Gap F regression: bars going stale while the tab refreshes.
    const qc = seed();
    await qc.invalidateQueries({ queryKey: segmentKeys.all(ASSET) });
    expect(qc.getQueryState(segmentKeys.bars(ASSET))?.isInvalidated).toBe(true);
  });

  it('marks every segment-plane key stale in one call', async () => {
    const qc = seed();
    await qc.invalidateQueries({ queryKey: segmentKeys.all(ASSET) });
    for (const key of [
      segmentKeys.bars(ASSET),
      segmentKeys.page(ASSET, 'audio.transcript', 'production'),
      segmentKeys.page(ASSET, 'audio.transcript', 'candidate'),
      segmentKeys.versions(ASSET, 'audio.transcript'),
      segmentKeys.diff(ASSET, 'audio.transcript', 1, 2),
    ]) {
      expect(qc.getQueryState(key)?.isInvalidated, JSON.stringify(key)).toBe(true);
    }
  });

  it('leaves another asset alone', async () => {
    const qc = seed();
    qc.setQueryData(segmentKeys.bars('ast-2'), []);
    await qc.invalidateQueries({ queryKey: segmentKeys.all(ASSET) });
    expect(qc.getQueryState(segmentKeys.bars('ast-2'))?.isInvalidated).toBe(false);
  });

  it('would cover a key added later without changing the call site', async () => {
    // The actual point of a prefix: a future key under the plane is covered by
    // construction, so a new surface cannot silently go stale.
    const qc = seed();
    const future = [...segmentKeys.all(ASSET), 'some-future-surface'] as const;
    qc.setQueryData(future, {});
    await qc.invalidateQueries({ queryKey: segmentKeys.all(ASSET) });
    expect(qc.getQueryState(future)?.isInvalidated).toBe(true);
  });
});

describe('resolveLaneAlias', () => {
  it('reads production by default', () => {
    const state = resolveLaneAlias(summary({ production: 3 }), false);
    expect(state).toMatchObject({ alias: 'production', version: 3, provisional: false });
  });

  it('does NOT fall back to candidate when production is absent', () => {
    // The defect this replaces: a candidate-only lane rendering as approved.
    const state = resolveLaneAlias(summary({ candidate: 2 }), false);
    expect(state).toEqual({ alias: null, reason: 'candidate-not-enabled' });
  });

  it('distinguishes "never committed" from "draft you have not opted into"', () => {
    // Collapsing these into one falsy value is what hid the second case.
    expect(resolveLaneAlias(summary(), false)).toEqual({ alias: null, reason: 'empty' });
    expect(resolveLaneAlias(summary({ candidate: 1 }), false)).toEqual({
      alias: null,
      reason: 'candidate-not-enabled',
    });
  });

  it('reveals a candidate-only lane once opted in, marked provisional', () => {
    const state = resolveLaneAlias(summary({ candidate: 2 }), true);
    expect(state).toMatchObject({ alias: 'candidate', version: 2, provisional: true });
  });

  it('prefers the candidate over production once opted in', () => {
    // A reviewer comparing versions asked to see the draft; showing production
    // anyway would make the toggle look broken.
    const state = resolveLaneAlias(summary({ production: 3, candidate: 4 }), true);
    expect(state).toMatchObject({ alias: 'candidate', version: 4, provisional: true });
  });

  it('reports that a candidate exists so the opt-in can be offered', () => {
    const withCandidate = resolveLaneAlias(summary({ production: 3, candidate: 4 }), false);
    expect(withCandidate).toMatchObject({ alias: 'production', candidateAvailable: true });
    const without = resolveLaneAlias(summary({ production: 3 }), false);
    expect(without).toMatchObject({ alias: 'production', candidateAvailable: false });
  });

  it('does not offer an opt-in when the candidate IS production', () => {
    // Both aliases resolve to the same rows, so a toggle would change nothing —
    // a control that does nothing reads as broken. Matches `laneChip`, which only
    // reports a candidate as pending when it differs.
    const state = resolveLaneAlias(summary({ production: 2, candidate: 2 }), false);
    expect(state).toMatchObject({ alias: 'production', candidateAvailable: false });
  });

  it('keeps reading production even if opted in when the candidate IS production', () => {
    const state = resolveLaneAlias(summary({ production: 2, candidate: 2 }), true);
    expect(state).toMatchObject({ alias: 'production', provisional: false });
  });

  it('never reports provisional for a production read', () => {
    for (const enabled of [true, false]) {
      const state = resolveLaneAlias(summary({ production: 3 }), enabled);
      expect(state).toMatchObject({ alias: 'production', provisional: false });
    }
  });
});
