import { describe, it, expect } from 'vitest';
import { nodeReference, referenceablePaths } from '../nodeReference';

describe('nodeReference', () => {
  it('is the syntax the runtime resolves', () => {
    expect(nodeReference('transcribe', 'transcript.text')).toBe(
      '{{nodes.transcribe.output.transcript.text}}'
    );
  });
});

describe('referenceablePaths — mirrors the runtime resolver', () => {
  it('lists nested dict keys, parents first', () => {
    expect(referenceablePaths({ a: 1, b: { c: 'x' } }).map((p) => p.path)).toEqual([
      'a',
      'b',
      'b.c',
    ]);
  });

  it('reads through a `data` envelope, as the resolver does', () => {
    expect(referenceablePaths({ data: { asset_id: 'x' }, meta: {} }).map((p) => p.path)).toEqual([
      'asset_id',
    ]);
  });

  it('offers a list whole, never an index into it', () => {
    const paths = referenceablePaths({ segments: [{ start: 0 }, { start: 1 }] });
    expect(paths).toEqual([{ path: 'segments', type: 'array', sample: '[2]' }]);
  });

  it('skips keys the resolver cannot address, and everything under them', () => {
    expect(referenceablePaths({ 'has-dash': { x: 1 }, ok_key: 1 }).map((p) => p.path)).toEqual([
      'ok_key',
    ]);
  });

  it('shows a short sample of each value', () => {
    const [p] = referenceablePaths({ text: 'x'.repeat(200) });
    expect(p.type).toBe('string');
    expect(p.sample.length).toBeLessThanOrEqual(60);
  });

  it('stops at the limit', () => {
    const big = Object.fromEntries(Array.from({ length: 200 }, (_, i) => [`k${i}`, i]));
    expect(referenceablePaths(big, { limit: 10 })).toHaveLength(10);
  });

  it('returns nothing for a non-object output', () => {
    expect(referenceablePaths('hello')).toEqual([]);
    expect(referenceablePaths(null)).toEqual([]);
  });
});
