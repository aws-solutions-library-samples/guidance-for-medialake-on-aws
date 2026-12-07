/**
 * VectorIndexList — Component Tests
 *
 * The registry has always carried what makes a vector index legible — a human
 * name, a description, the source modality, which aspect was embedded, the
 * geometry and the store — and none of it was reachable from the UI. These tests
 * assert the identity columns actually render, because a grid that silently drops
 * one of them looks exactly like a grid that never had it.
 */

import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';

// Mocks

const mockUseVectorIndexes = vi.fn();

vi.mock('../api', () => ({
  useVectorIndexes: (...args: unknown[]) => mockUseVectorIndexes(...args),
}));

const tCalls: string[] = [];
// Honours `defaultValue`, because the granularity cell relies on it to degrade an
// unmapped server value to itself rather than to a visible translation key. A stub that
// always echoed the key would report that fallback as working when it is not wired.
const mockT = (key: string, options?: Record<string, unknown>) => {
  tCalls.push(key);
  if (options && 'defaultValue' in options && !KNOWN_KEYS.has(key)) {
    return String(options.defaultValue);
  }
  return key;
};

/** The keys this feature's locale file actually defines, for the fallback test above. */
const KNOWN_KEYS = new Set([
  'INDEXES.GRANULARITY.ASSET',
  'INDEXES.GRANULARITY.SEGMENT',
  'INDEXES.GRANULARITY.FRAME',
  'INDEXES.GRANULARITY.REGION',
]);

const i18nStub = {
  t: mockT,
  i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
  currentLanguage: 'en',
  changeLanguage: vi.fn(),
  isRTL: false,
  ready: true,
};

vi.mock('@/i18n', () => ({ useI18n: () => i18nStub }));
vi.mock('@/hooks/useI18n', () => ({ useI18n: () => i18nStub }));

// Imports (after mocks)

import { VectorIndexList } from '../components/VectorIndexList';
import type { VectorIndex } from '../types';

// Fixtures

/** Shaped on the real record: `vidx-video-text-segment`, the transcript lane. */
function createVectorIndex(overrides: Partial<VectorIndex> = {}): VectorIndex {
  return {
    indexId: 'vidx-video-text-segment',
    ordinal: 6,
    slug: 'video-text-segment',
    name: 'Video · Transcript · Segment',
    description: 'Marengo 3.0 transcript clip embeddings for video.',
    modality: 'video',
    representation: 'text',
    granularity: 'segment',
    geometry: {
      dimension: 512,
      similarityMetric: 'cosine',
      engine: 'faiss',
      method: 'hnsw',
    },
    backend: 'opensearch',
    revision: 1,
    status: 'active',
    isSystem: true,
    provisioningMode: 'system',
    concreteIndex: 'vec-osm-0006-r001',
    readAlias: 'vec-osm-0006-read',
    writeAlias: 'vec-osm-0006-write',
    s3IndexName: null,
    acceptsWrites: true,
    isReadable: true,
    createdAt: '2026-09-01T21:07:26Z',
    updatedAt: '2026-09-01T21:07:26Z',
    version: 1,
    errorMessage: null,
    ...overrides,
  };
}

function mockList(items: VectorIndex[], extra: Record<string, unknown> = {}) {
  mockUseVectorIndexes.mockReturnValue({
    data: { items },
    isLoading: false,
    error: null,
    refetch: vi.fn(),
    ...extra,
  });
}

// Tests

describe('VectorIndexList', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    tCalls.length = 0;
  });

  it('renders a grid with the identity columns', () => {
    mockList([createVectorIndex()]);
    render(<VectorIndexList />);

    expect(screen.getByRole('grid')).toBeInTheDocument();
    for (const key of [
      'INDEXES.COLUMNS.NAME',
      'INDEXES.COLUMNS.DESCRIPTION',
      'INDEXES.COLUMNS.MODALITY',
      'INDEXES.COLUMNS.REPRESENTATION',
      'INDEXES.COLUMNS.GRANULARITY',
      'INDEXES.COLUMNS.DIMENSIONS',
      'INDEXES.COLUMNS.STORAGE',
      'INDEXES.COLUMNS.STATUS',
    ]) {
      expect(screen.getByText(key)).toBeInTheDocument();
    }
  });

  it('shows the human name and the route alias together', () => {
    // The alias is what a search profile's channel pins, so it is the identifier
    // an operator correlates a search plan against. The name alone is not enough
    // to do that, and the alias alone is what the page had before.
    mockList([createVectorIndex()]);
    render(<VectorIndexList />);

    expect(screen.getByText('Video · Transcript · Segment')).toBeInTheDocument();
    expect(screen.getByText('video-text-segment')).toBeInTheDocument();
  });

  it('renders the description', () => {
    mockList([createVectorIndex()]);
    render(<VectorIndexList />);
    expect(
      screen.getByText('Marengo 3.0 transcript clip embeddings for video.')
    ).toBeInTheDocument();
  });

  it('shows dimension and similarity metric together', () => {
    // Neither is meaningful alone: two 512-wide indexes under different metrics
    // are still incomparable spaces.
    mockList([createVectorIndex()]);
    render(<VectorIndexList />);

    expect(screen.getByText('512')).toBeInTheDocument();
    expect(screen.getByText('INDEXES.METRIC.COSINE')).toBeInTheDocument();
  });

  it('distinguishes modality from representation', () => {
    // The whole reason both columns exist. `video` + `text` is a transcript;
    // `text` + `text` is a document's own words. A grid showing only one of them
    // cannot tell those apart, which is the same collapse that made the search
    // side weight the transcript lane as metadata.
    mockList([createVectorIndex()]);
    render(<VectorIndexList />);

    expect(screen.getByText('INDEXES.MODALITY.VIDEO')).toBeInTheDocument();
    expect(screen.getByText('INDEXES.REPRESENTATION.TEXT')).toBeInTheDocument();
  });

  it('labels the vector store per row', () => {
    mockList([
      createVectorIndex(),
      createVectorIndex({
        indexId: 'vidx-video-visual-segment-shot',
        slug: 'video-visual-segment-shot',
        name: 'Video · Visual · Shot centroid',
        representation: 'visual',
        backend: 's3_vector',
      }),
    ]);
    render(<VectorIndexList />);

    expect(screen.getByText('INDEXES.STORAGE.OPENSEARCH')).toBeInTheDocument();
    expect(screen.getByText('INDEXES.STORAGE.S3_VECTOR')).toBeInTheDocument();
  });

  it('delegates the empty state to the shared grid', () => {
    mockList([]);
    render(<VectorIndexList />);
    expect(screen.getByText('STATE.EMPTY')).toBeInTheDocument();
  });

  it('delegates the error state to the shared grid', () => {
    mockUseVectorIndexes.mockReturnValue({
      data: undefined,
      isLoading: false,
      error: new Error('boom'),
      refetch: vi.fn(),
    });
    render(<VectorIndexList />);
    expect(screen.getByRole('alert')).toBeInTheDocument();
  });

  it('exposes no row-level actions', () => {
    // Read-only by design: a vector index's identity IS its geometry and triple,
    // so changing it means re-embedding the corpus. An actions column here could
    // only offer controls that fail.
    mockList([createVectorIndex()]);
    render(<VectorIndexList />);
    expect(screen.queryByText('INDEXES.COLUMNS.ACTIONS')).not.toBeInTheDocument();
  });
});

describe('granularity is presented, not dumped', () => {
  it('localises the granularity rather than printing the wire enum', () => {
    // THE DEFECT: the cell rendered `row.original.granularity` directly, so this column
    // showed the lowercase wire value (`segment`, `frame`) in a user-facing table and was
    // identical in French. AGENTS.md rule 1 makes `t()` mandatory for user-facing strings,
    // and a raw enum is exactly what the review brief prohibits surfacing.
    mockList([createVectorIndex({ granularity: 'segment' })]);
    render(<VectorIndexList />);

    expect(screen.getByText('INDEXES.GRANULARITY.SEGMENT')).toBeInTheDocument();
    expect(screen.queryByText('segment')).not.toBeInTheDocument();
  });

  it('falls back to the raw value for a granularity it has no translation for', () => {
    // The vocabulary is server-owned (`asset|segment|frame|region` today) and can gain a
    // member without this table changing. An unmapped value must read as itself — showing
    // a literal `INDEXES.GRANULARITY.VOLUME` to a user is worse than showing `volume`.
    mockList([createVectorIndex({ granularity: 'volume' as never })]);
    render(<VectorIndexList />);

    expect(screen.getByText('volume')).toBeInTheDocument();
    expect(screen.queryByText('INDEXES.GRANULARITY.VOLUME')).not.toBeInTheDocument();
  });
});
