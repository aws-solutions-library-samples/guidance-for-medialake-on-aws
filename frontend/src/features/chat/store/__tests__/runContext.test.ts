import { describe, expect, it } from 'vitest';
import { dropRunContext, stageRunContext, takeRunContext } from '../runContext';

const mention = { type: 'asset', key: 'title', value: 'A', id: 'a-1', displayValue: 'A' };

describe('run context', () => {
  it('is taken exactly once', () => {
    stageRunContext('s-1', { mentions: [mention], omitPageContext: true });
    expect(takeRunContext('s-1')).toEqual({ mentions: [mention], omitPageContext: true });
    expect(takeRunContext('s-1')).toEqual({ mentions: [], omitPageContext: false });
  });

  it('belongs to its session only', () => {
    stageRunContext('s-1', { mentions: [mention] });
    expect(takeRunContext('s-2').mentions).toEqual([]);
    expect(takeRunContext('s-1').mentions).toEqual([mention]);
  });

  it('stores nothing for the default choice, and can be dropped', () => {
    stageRunContext('s-3', {});
    expect(takeRunContext('s-3')).toEqual({ mentions: [], omitPageContext: false });
    stageRunContext('s-4', { omitPageContext: true });
    dropRunContext('s-4');
    expect(takeRunContext('s-4').omitPageContext).toBe(false);
  });

  it('gives the empty choice without a session', () => {
    expect(takeRunContext(undefined)).toEqual({ mentions: [], omitPageContext: false });
  });
});
