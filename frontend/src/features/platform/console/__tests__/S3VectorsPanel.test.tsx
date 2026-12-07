/**
 * S3VectorsPanel — the index browser and query-by-key form.
 *
 * The behaviours worth pinning: the index list renders and is selectable, selecting
 * an index reveals its geometry, the query is gated on a key being present (so it
 * cannot fire empty), and neighbours render as a table when the payload has the
 * expected shape. The bucket is displayed but never an input — that is the security
 * property, and a regression turning it into a field would be visible here.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

const mockT = (key: string) => key;

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: mockT,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@/shared/utils/format', () => ({ formatNumber: (n: number) => String(n) }));

const mutate = vi.fn();
let indexesResult: Record<string, unknown> = {};
let detailResult: Record<string, unknown> = {};
let queryResult: Record<string, unknown> = {};

vi.mock('../api', () => ({
  useS3VectorIndexes: () => indexesResult,
  useS3VectorIndexDetail: (index: string | null) => (index ? detailResult : { isLoading: false }),
  useRunS3VectorsQuery: () => ({ mutate, ...queryResult }),
}));

import { S3VectorsPanel } from '../components/S3VectorsPanel';

function setup() {
  indexesResult = {
    isLoading: false,
    isError: false,
    data: {
      bucket: 'ex2-dev-vectors',
      indexes: [
        { indexName: 'vec-s3-0002', creationTime: '2026-07-01T00:00:00Z' },
        { indexName: 'vec-s3-0005' },
      ],
    },
  };
  detailResult = {
    isLoading: false,
    isError: false,
    data: {
      index: {
        indexName: 'vec-s3-0002',
        dimension: 384,
        distanceMetric: 'cosine',
        dataType: 'float32',
        metadataConfiguration: { nonFilterableMetadataKeys: ['source_uri'] },
      },
    },
  };
  queryResult = { isPending: false, data: undefined, error: null };
  mutate.mockClear();
}

describe('S3VectorsPanel', () => {
  it('lists the indexes and shows the bucket it is scoped to', () => {
    setup();
    render(<S3VectorsPanel />);
    expect(screen.getByText('vec-s3-0002')).toBeInTheDocument();
    expect(screen.getByText('vec-s3-0005')).toBeInTheDocument();
    // The bucket is configuration, shown for context and never an input.
    expect(screen.getByText('ex2-dev-vectors')).toBeInTheDocument();
    expect(screen.queryByLabelText(/BUCKET/)).not.toBeInTheDocument();
  });

  it('reveals index geometry after selecting an index', async () => {
    setup();
    const user = userEvent.setup();
    render(<S3VectorsPanel />);

    expect(screen.queryByText('SERVICE_CONSOLE.S3V.DIMENSION')).not.toBeInTheDocument();
    await user.click(screen.getAllByRole('button', { name: 'SERVICE_CONSOLE.S3V.SELECT' })[0]);

    expect(screen.getByText('SERVICE_CONSOLE.S3V.DIMENSION')).toBeInTheDocument();
    expect(screen.getByText('384')).toBeInTheDocument();
    expect(screen.getByText('cosine')).toBeInTheDocument();
  });

  it('does not query until a key is supplied', async () => {
    setup();
    const user = userEvent.setup();
    render(<S3VectorsPanel />);
    await user.click(screen.getAllByRole('button', { name: 'SERVICE_CONSOLE.S3V.SELECT' })[0]);

    const search = screen.getByRole('button', { name: /S3V.QUERY$/ });
    expect(search).toBeDisabled();
    await user.click(search);
    expect(mutate).not.toHaveBeenCalled();
  });

  it('queries by key with the selected index and top-k', async () => {
    setup();
    const user = userEvent.setup();
    render(<S3VectorsPanel />);
    await user.click(screen.getAllByRole('button', { name: 'SERVICE_CONSOLE.S3V.SELECT' })[0]);

    await user.type(screen.getByLabelText('SERVICE_CONSOLE.S3V.QUERY_KEY'), 'asset-1');
    await user.click(screen.getByRole('button', { name: /S3V.QUERY$/ }));

    expect(mutate).toHaveBeenCalledWith({ index: 'vec-s3-0002', key: 'asset-1', topK: 10 });
  });

  it('renders neighbours as a table when the payload has the expected shape', () => {
    setup();
    queryResult = {
      isPending: false,
      error: null,
      data: {
        ok: true,
        result: {
          index: 'vec-s3-0002',
          topK: 10,
          queriedKey: 'asset-1',
          vectors: [{ key: 'asset-2', distance: 0.0432, metadata: { asset_id: 'asset-2' } }],
        },
      },
    };
    render(<S3VectorsPanel />);

    expect(screen.getByText('SERVICE_CONSOLE.S3V.NEIGHBOURS')).toBeInTheDocument();
    expect(screen.getByText('asset-2')).toBeInTheDocument();
    expect(screen.getByText('0.0432')).toBeInTheDocument();
  });
});
