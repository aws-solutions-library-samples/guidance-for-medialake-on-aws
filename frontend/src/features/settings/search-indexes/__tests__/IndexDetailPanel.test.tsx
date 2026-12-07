/**
 * IndexDetailPanel — Component Tests
 *
 * Tests that the detail panel renders index configuration, hides the
 * delete button for system indexes, shows action buttons based on status,
 * and uses i18n for all strings.
 *
 */

import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';

// Mocks

const mockUseSearchIndex = vi.fn();
const mockActivateMutate = vi.fn();
const mockDeactivateMutate = vi.fn();
const mockDeleteMutate = vi.fn();

vi.mock('../api', () => ({
  useSearchIndex: (...args: unknown[]) => mockUseSearchIndex(...args),
  useActivateSearchIndex: () => ({
    mutate: mockActivateMutate,
    isPending: false,
  }),
  useDeactivateSearchIndex: () => ({
    mutate: mockDeactivateMutate,
    isPending: false,
  }),
  useDeleteSearchIndex: () => ({
    mutate: mockDeleteMutate,
    isPending: false,
  }),
}));

const tCalls: string[] = [];
const mockT = (key: string) => {
  tCalls.push(key);
  return key;
};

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

vi.mock('@/hooks/useI18n', () => ({
  useI18n: () => ({
    t: mockT,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

// Imports (after mocks)

import { IndexDetailPanel } from '../components/IndexDetailPanel';
import type { SearchIndex } from '../types';

// Fixtures

function createIndex(overrides: Partial<SearchIndex> = {}): SearchIndex {
  return {
    indexId: 'sidx-abc123',
    tenantId: 't-test',
    entityType: 'SEARCH_INDEX',
    name: 'Test Index',
    description: 'A test search index',
    indexType: 'keyword',
    status: 'active',
    storageBackend: 'opensearch',
    physicalIndexName: 't-test-keyword-sidx-abc123',
    provisioningMode: 'admin',
    isSystem: false,
    isDefault: false,
    keywordConfig: { schemaId: 'schema-1' },
    createdBy: 'user-1',
    updatedBy: 'user-1',
    version: 3,
    createdAt: '2025-06-01T00:00:00Z',
    updatedAt: '2025-06-15T00:00:00Z',
    ...overrides,
  };
}

// Tests

describe('IndexDetailPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    tCalls.length = 0;
  });

  it('renders loading state when data is loading', () => {
    mockUseSearchIndex.mockReturnValue({ data: undefined, isLoading: true, error: null });

    render(<IndexDetailPanel indexId="sidx-abc123" onClose={vi.fn()} />);

    expect(screen.getByRole('status')).toBeInTheDocument();
  });

  it('renders error state when fetch fails', () => {
    mockUseSearchIndex.mockReturnValue({
      data: undefined,
      isLoading: false,
      error: new Error('Not found'),
    });

    render(<IndexDetailPanel indexId="sidx-abc123" onClose={vi.fn()} />);

    expect(screen.getByText('INDEXES.ERRORS.LOAD_FAILED')).toBeInTheDocument();
  });

  it('renders index name and description', () => {
    mockUseSearchIndex.mockReturnValue({
      data: createIndex({ name: 'My Index', description: 'Index description' }),
      isLoading: false,
      error: null,
    });

    render(<IndexDetailPanel indexId="sidx-abc123" onClose={vi.fn()} />);

    expect(screen.getByText('My Index')).toBeInTheDocument();
    expect(screen.getByText('Index description')).toBeInTheDocument();
  });

  it('renders status and type badges', () => {
    mockUseSearchIndex.mockReturnValue({
      data: createIndex({ status: 'active', isSystem: false }),
      isLoading: false,
      error: null,
    });

    render(<IndexDetailPanel indexId="sidx-abc123" onClose={vi.fn()} />);

    expect(tCalls).toContain('INDEXES.STATUS.ACTIVE');
    expect(tCalls).toContain('INDEXES.TYPE.CUSTOM');
  });

  it('renders System badge for system indexes', () => {
    mockUseSearchIndex.mockReturnValue({
      data: createIndex({ isSystem: true }),
      isLoading: false,
      error: null,
    });

    render(<IndexDetailPanel indexId="sidx-abc123" onClose={vi.fn()} />);

    expect(tCalls).toContain('INDEXES.TYPE.SYSTEM');
  });

  it('hides delete button for system indexes', () => {
    mockUseSearchIndex.mockReturnValue({
      data: createIndex({ isSystem: true, status: 'active' }),
      isLoading: false,
      error: null,
    });

    render(<IndexDetailPanel indexId="sidx-abc123" onClose={vi.fn()} />);

    expect(screen.queryByText('INDEXES.ACTIONS.DELETE')).not.toBeInTheDocument();
  });

  it('shows delete button for non-system indexes', () => {
    mockUseSearchIndex.mockReturnValue({
      data: createIndex({ isSystem: false, status: 'active' }),
      isLoading: false,
      error: null,
    });

    render(<IndexDetailPanel indexId="sidx-abc123" onClose={vi.fn()} />);

    expect(screen.getByText('INDEXES.ACTIONS.DELETE')).toBeInTheDocument();
  });

  it('shows deactivate button for active indexes', () => {
    mockUseSearchIndex.mockReturnValue({
      data: createIndex({ status: 'active' }),
      isLoading: false,
      error: null,
    });

    render(<IndexDetailPanel indexId="sidx-abc123" onClose={vi.fn()} />);

    expect(screen.getByText('INDEXES.ACTIONS.DEACTIVATE')).toBeInTheDocument();
    expect(screen.queryByText('INDEXES.ACTIONS.ACTIVATE')).not.toBeInTheDocument();
  });

  it('shows activate button for deactivated indexes', () => {
    mockUseSearchIndex.mockReturnValue({
      data: createIndex({ status: 'deactivated' }),
      isLoading: false,
      error: null,
    });

    render(<IndexDetailPanel indexId="sidx-abc123" onClose={vi.fn()} />);

    expect(screen.getByText('INDEXES.ACTIONS.ACTIVATE')).toBeInTheDocument();
    expect(screen.queryByText('INDEXES.ACTIONS.DEACTIVATE')).not.toBeInTheDocument();
  });

  it('shows error message for failed indexes', () => {
    mockUseSearchIndex.mockReturnValue({
      data: createIndex({ status: 'failed', errorMessage: 'Provisioning timed out' }),
      isLoading: false,
      error: null,
    });

    render(<IndexDetailPanel indexId="sidx-abc123" onClose={vi.fn()} />);

    expect(screen.getByText('INDEXES.DETAIL.ERROR_MESSAGE')).toBeInTheDocument();
    expect(screen.getByText('Provisioning timed out')).toBeInTheDocument();
  });

  it('renders configuration details', () => {
    mockUseSearchIndex.mockReturnValue({
      data: createIndex({
        physicalIndexName: 't-test-keyword-sidx-abc',
        version: 5,
      }),
      isLoading: false,
      error: null,
    });

    render(<IndexDetailPanel indexId="sidx-abc123" onClose={vi.fn()} />);

    expect(tCalls).toContain('INDEXES.DETAIL.CONFIGURATION');
    expect(tCalls).toContain('INDEXES.DETAIL.INDEX_TYPE');
    expect(tCalls).toContain('INDEXES.DETAIL.STORAGE_BACKEND');
    expect(tCalls).toContain('INDEXES.DETAIL.PHYSICAL_INDEX');
    expect(tCalls).toContain('INDEXES.DETAIL.VERSION');
  });

  it('renders vector config details for vector indexes', () => {
    mockUseSearchIndex.mockReturnValue({
      data: createIndex({
        indexType: 'vector',
        keywordConfig: undefined,
        vectorConfig: {
          dimensions: 1024,
          similarityMetric: 'cosine',
          modality: 'video',
        },
      }),
      isLoading: false,
      error: null,
    });

    render(<IndexDetailPanel indexId="sidx-abc123" onClose={vi.fn()} />);

    expect(tCalls).toContain('INDEXES.FORM.VECTOR_CONFIG');
    expect(tCalls).toContain('INDEXES.FORM.DIMENSIONS');
    expect(tCalls).toContain('INDEXES.FORM.SIMILARITY_METRIC');
    expect(tCalls).toContain('INDEXES.FORM.MODALITY');
  });

  it('does not render panel when indexId is null', () => {
    mockUseSearchIndex.mockReturnValue({ data: undefined, isLoading: false, error: null });

    const { container } = render(<IndexDetailPanel indexId={null} onClose={vi.fn()} />);

    // Dialog should not be open (isOpen={!!indexId} = false)
    // The dialog content should not be visible
    expect(screen.queryByText('INDEXES.DETAIL.CONFIGURATION')).not.toBeInTheDocument();
    expect(container.querySelector('[role="status"]')).not.toBeInTheDocument();
  });

  it('uses i18n keys for all displayed strings', () => {
    mockUseSearchIndex.mockReturnValue({
      data: createIndex(),
      isLoading: false,
      error: null,
    });

    render(<IndexDetailPanel indexId="sidx-abc123" onClose={vi.fn()} />);

    expect(tCalls).toContain('INDEXES.DETAIL.CONFIGURATION');
    expect(tCalls).toContain('INDEXES.DETAIL.CREATED_BY');
    expect(tCalls).toContain('INDEXES.COLUMNS.CREATED');
  });
});
