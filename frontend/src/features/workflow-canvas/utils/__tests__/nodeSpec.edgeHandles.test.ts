import { describe, it, expect } from 'vitest';
import { carryHandles, withEdgeHandles } from '../nodeSpec';

describe('withEdgeHandles — a recorded edge can always attach', () => {
  const catalog = carryHandles([{ name: 'source', types: ['data'] }], false);

  it('leaves the handles alone when every edge names one that exists', () => {
    expect(withEdgeHandles(catalog, ['source', null, undefined], false)).toBe(catalog);
  });

  it('adds a handle for each name the catalog lacks, accepting anything', () => {
    const out = withEdgeHandles(catalog, ['source', 'job_handle', 'job_handle'], false);
    expect(out.map((h) => h.name)).toEqual(['source', 'job_handle']);
    expect(out[1].types).toEqual(['any']);
  });

  it('works from an empty catalog — the node is not in it at all', () => {
    expect(withEdgeHandles([], ['trigger'], true).map((h) => h.name)).toEqual(['trigger']);
  });
});
