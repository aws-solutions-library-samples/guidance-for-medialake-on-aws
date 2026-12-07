import { describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import type React from 'react';
import { formatTimecode, graphResultFrom, momentsOf, momentSearch } from '../graph/format';
import { togetherPlan } from '../graph/api';
import { GraphResultView, VISIBLE_MOMENTS } from '../graph/GraphResultView';
import type { GraphSearchResult, GraphSegment } from '../graph/types';

vi.mock('@tanstack/react-router', () => ({
  Link: ({
    children,
    params,
    search,
    ...rest
  }: {
    children: React.ReactNode;
    params: { assetId: string };
    search: Record<string, number>;
    'aria-label'?: string;
  }) => (
    <a
      href={`/assets/${params.assetId}?${new URLSearchParams(
        Object.entries(search).map(([k, v]) => [k, String(v)])
      ).toString()}`}
      aria-label={rest['aria-label']}
    >
      {children}
    </a>
  ),
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts
        ? `${key}(${Object.entries(opts)
            .map(([k, v]) => `${k}=${String(v)}`)
            .join(',')})`
        : key,
  }),
}));

const moment = (i: number, extra: Partial<GraphSegment> = {}): GraphSegment => ({
  assetId: 'a1',
  assetTitle: 'news-briefing.mp4',
  segmentId: `s${i}`,
  lane: 'editorial.interviews',
  startMs: 335_762 + i * 1000,
  endMs: 534_789,
  evidence: [
    {
      as: 'calloway',
      entityId: 'e-b',
      name: 'Edmund Calloway',
      kind: 'mention',
      via: { id: 'e-iv', name: 'RNC interview' },
    },
    { as: 'ashby', entityId: 'e-t', name: 'Warren Ashby', kind: 'mention' },
    { as: 'ashby', entityId: 'e-t', name: 'Warren Ashby', kind: 'speaker' },
  ],
  ...extra,
});

const result = (overrides: Partial<GraphSearchResult> = {}): GraphSearchResult => ({
  status: 'ok',
  entities: [],
  groups: [
    {
      entity: { id: 'e-mke', name: 'Milwaukee', type: 'location' },
      level: 'segment',
      assetCount: 1,
      segmentCount: 1,
      assets: ['a1'],
      segments: [0],
    },
  ],
  assets: [],
  segments: [moment(0)],
  totals: { assets: 1, segments: 1 },
  explain: [
    'Found Edmund Calloway (person), Warren Ashby (person).',
    'Segments where both appear: 1.',
  ],
  truncated: false,
  ...overrides,
});

describe('format', () => {
  it('formats timecodes', () => {
    expect(formatTimecode(335_762)).toBe('5:35');
    expect(formatTimecode(3_725_000)).toBe('1:02:05');
    expect(formatTimecode(null)).toBe('');
    expect(formatTimecode(-1)).toBe('');
  });

  it('builds the moment deep link in seconds', () => {
    expect(momentSearch(335_762, 534_789)).toEqual({ t: 335.762, te: 534.789 });
    expect(momentSearch(1000, 1000)).toEqual({ t: 1 });
    expect(momentSearch(null, 5)).toEqual({});
  });

  it('reads a result from every shape a tool call returns', () => {
    const r = result();
    expect(graphResultFrom(r)).toBe(r);
    expect(graphResultFrom({ data: r })).toEqual(r);
    expect(graphResultFrom(JSON.stringify({ data: r }))).toEqual(r);
    expect(
      graphResultFrom({ content: [{ type: 'text', text: JSON.stringify({ data: r }) }] })
    ).toEqual(r);
    expect(graphResultFrom({ items: [] })).toBeNull();
    expect(graphResultFrom('not json')).toBeNull();
  });
});

describe('momentsOf', () => {
  it('collapses lanes covering the same stretch into the most precise segment', () => {
    const interview = moment(0, { segmentId: 'iv', startMs: 335_000, endMs: 535_000 });
    const story = moment(0, { segmentId: 'story', startMs: 289_000, endMs: 553_000 });
    const turn = moment(0, { segmentId: 'turn', startMs: 400_000, endMs: 404_000 });
    const elsewhere = moment(0, { segmentId: 'other', startMs: 900_000, endMs: 910_000 });
    const otherAsset = moment(0, {
      assetId: 'a2',
      segmentId: 'a2',
      startMs: 335_000,
      endMs: 535_000,
    });
    const out = momentsOf([interview, story, turn, elsewhere, otherAsset]);
    expect(out.map((m) => [m.segment.segmentId, m.overlapping, m.indexes])).toEqual([
      ['iv', 1, [0, 1]],
      ['turn', 0, [2]],
      ['other', 0, [3]],
      ['a2', 0, [4]],
    ]);
  });
});

describe('togetherPlan', () => {
  it('needs two distinct entities', () => {
    expect(togetherPlan(['e1'])).toBeNull();
    expect(togetherPlan(['e1', 'e1'])).toBeNull();
  });

  it('puts each entity in its own set and groups by location', () => {
    expect(togetherPlan(['e1', 'e2', 'e1'])).toEqual({
      entities: [
        { as: 'e0', ids: ['e1'] },
        { as: 'e1', ids: ['e2'] },
      ],
      assets: { withAll: ['e0', 'e1'] },
      segments: { withAll: ['e0', 'e1'], limit: 50 },
      groupBy: { type: 'location' },
      limit: 20,
    });
  });
});

describe('GraphResultView', () => {
  it('shows the summary, places and a moment that opens the player at its time', () => {
    render(<GraphResultView result={result()} />);
    expect(screen.getByText(/GRAPH.ASSETS\(count=1\) · GRAPH.MOMENTS\(count=1\)/)).toBeTruthy();
    const groups = screen.getByTestId('graph-groups');
    expect(within(groups).getByText('GRAPH.PLACES:')).toBeTruthy();
    expect(within(groups).getByText('Milwaukee')).toBeTruthy();
    const link = screen.getByRole('link');
    expect(link.getAttribute('href')).toBe('/assets/a1?t=335.762&te=534.789');
    expect(link.textContent).toContain('5:35–8:54');
    // The strongest kind per person, and the interview it came through.
    const row = screen.getByTestId('graph-moment');
    expect(row.textContent).toContain(
      'Edmund Calloway GRAPH.KIND_MENTION GRAPH.VIA(name=RNC interview)'
    );
    expect(row.textContent).toContain('Warren Ashby GRAPH.KIND_SPEAKER');
    expect(row.textContent).not.toContain('Warren Ashby GRAPH.KIND_MENTION');
  });

  it('keeps extra moments and the explanation behind disclosures', () => {
    const segments = Array.from({ length: VISIBLE_MOMENTS + 2 }, (_, i) =>
      moment(i, { startMs: i * 100_000, endMs: i * 100_000 + 5_000 })
    );
    render(<GraphResultView result={result({ segments, totals: { assets: 1, segments: 6 } })} />);
    expect(screen.getByText('GRAPH.MORE(count=2)')).toBeTruthy();
    expect(screen.getByText('GRAPH.HOW')).toBeTruthy();
    expect(screen.getAllByTestId('graph-moment')).toHaveLength(VISIBLE_MOMENTS + 2);
  });

  it('asks which entity was meant instead of showing results', () => {
    render(
      <GraphResultView
        result={result({
          status: 'needs_clarification',
          entities: [
            {
              as: 'ashby',
              status: 'ambiguous',
              query: { name: 'Ashby' },
              candidates: [
                { id: 'e1', name: 'Warren Ashby', type: 'person' },
                { id: 'e2', name: 'Marion Ashby', type: 'person' },
              ],
            },
          ],
        })}
      />
    );
    expect(
      screen.getByText('GRAPH.AMBIGUOUS(name=Ashby,candidates=Warren Ashby, Marion Ashby)')
    ).toBeTruthy();
    expect(screen.queryByRole('link')).toBeNull();
  });

  it('says plainly when they never appear together', () => {
    render(
      <GraphResultView
        result={result({
          status: 'no_results',
          groups: [],
          segments: [],
          totals: { assets: 0, segments: 0 },
        })}
      />
    );
    expect(screen.getByText('GRAPH.NO_RESULTS')).toBeTruthy();
  });

  it('notes shared assets with no shared moment', () => {
    render(
      <GraphResultView
        result={result({ groups: [], segments: [], totals: { assets: 2, segments: 0 } })}
      />
    );
    expect(screen.getByText('GRAPH.ASSETS_ONLY')).toBeTruthy();
  });

  it('does not report missing moments when the plan asked only for assets', () => {
    render(
      <GraphResultView
        result={result({
          groups: [],
          segments: [],
          totals: { assets: 1, segments: 0 },
          asked: ['assets'],
        })}
      />
    );
    expect(screen.queryByText('GRAPH.ASSETS_ONLY')).toBeNull();
    expect(screen.getByText('GRAPH.ASSETS(count=1)')).toBeTruthy();
  });

  it('names what a plan with only hops reached', () => {
    render(
      <GraphResultView
        result={result({
          groups: [],
          segments: [],
          totals: { assets: 0, segments: 0 },
          asked: [],
          sets: [
            { as: 'p', size: 1 },
            {
              as: 'orgs',
              size: 1,
              reachedBy: [
                {
                  entityId: 'e-hr',
                  name: 'Harbor Research',
                  from: 'e-km',
                  relationship: 'affiliated-with',
                },
              ],
            },
          ],
        })}
      />
    );
    expect(screen.getByText('GRAPH.REACHED(names=Harbor Research)')).toBeTruthy();
    expect(screen.queryByText('GRAPH.ASSETS_ONLY')).toBeNull();
  });
});
