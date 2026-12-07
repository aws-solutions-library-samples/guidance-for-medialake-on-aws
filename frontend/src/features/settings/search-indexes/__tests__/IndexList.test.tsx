/**
 * IndexList — Component Tests
 *
 * Tests rendering of search indexes with correct status and type badges,
 * loading/empty/error states, click-to-select, and i18n usage.
 *
 */

import { render, screen, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';

// Mocks

const mockUseSearchIndexes = vi.fn();

vi.mock('../api', () => ({
  useSearchIndexes: (...args: unknown[]) => mockUseSearchIndexes(...args),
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

import { IndexList } from '../components/IndexList';
import type { SearchIndex } from '../types';

// Fixtures

function createIndex(overrides: Partial<SearchIndex> = {}): SearchIndex {
  return {
    indexId: 'sidx-abc123',
    tenantId: 't-test',
    entityType: 'SEARCH_INDEX',
    name: 'Test Index',
    description: 'A test index',
    indexType: 'keyword',
    status: 'active',
    storageBackend: 'opensearch',
    provisioningMode: 'admin',
    isSystem: false,
    isDefault: false,
    createdBy: 'user-1',
    updatedBy: 'user-1',
    version: 1,
    createdAt: '2025-06-01T00:00:00Z',
    updatedAt: '2025-06-01T00:00:00Z',
    ...overrides,
  };
}

// Tests

describe('IndexList', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    tCalls.length = 0;
  });

  it('renders loading state with spinner', () => {
    mockUseSearchIndexes.mockReturnValue({ data: undefined, isLoading: true, error: null });

    render(<IndexList onSelectIndex={vi.fn()} />);

    expect(screen.getByRole('status')).toBeInTheDocument();
  });

  it('renders the SHARED empty state, not a bespoke one', () => {
    // The card list printed INDEXES.TITLE + INDEXES.EMPTY_STATE itself. On the
    // shared grid the empty state is the grid's, so this asserts the standard
    // string — a page that reintroduced its own copy would fail here, which is
    // the regression worth catching.
    mockUseSearchIndexes.mockReturnValue({ data: [], isLoading: false, error: null });

    render(<IndexList onSelectIndex={vi.fn()} />);

    expect(screen.getByText('STATE.EMPTY')).toBeInTheDocument();
    expect(screen.queryByText('INDEXES.EMPTY_STATE')).not.toBeInTheDocument();
  });

  it('renders the SHARED error state and offers a retry', () => {
    mockUseSearchIndexes.mockReturnValue({
      data: undefined,
      isLoading: false,
      error: new Error('Network error'),
      refetch: vi.fn(),
    });

    render(<IndexList onSelectIndex={vi.fn()} />);

    // role=alert, not a silent empty table: an outage must not read as "no indexes".
    expect(screen.getByRole('alert')).toBeInTheDocument();
    expect(screen.getByText('STATE.LOAD_ERROR')).toBeInTheDocument();
  });

  it('renders indexes with name and description', () => {
    const indexes = [
      createIndex({ indexId: 'sidx-1', name: 'Assets Keyword' }),
      createIndex({ indexId: 'sidx-2', name: 'Video Vector', indexType: 'vector' }),
    ];
    mockUseSearchIndexes.mockReturnValue({ data: indexes, isLoading: false, error: null });

    render(<IndexList onSelectIndex={vi.fn()} />);

    expect(screen.getByText('Assets Keyword')).toBeInTheDocument();
    expect(screen.getByText('Video Vector')).toBeInTheDocument();
  });

  it("shows a content index's reconciler state and a dash for a registry index", () => {
    const indexes = [
      createIndex({
        indexId: 'assets_t1_r001',
        name: 'Assets and segments',
        isSystem: true,
        family: 'assets',
        state: 'pending-schemas',
        status: 'pending',
      }),
      createIndex({ indexId: 'sidx-2', name: 'Custom Index' }),
    ];
    mockUseSearchIndexes.mockReturnValue({ data: indexes, isLoading: false, error: null });

    render(<IndexList onSelectIndex={vi.fn()} />);

    expect(screen.getByText('INDEXES.COLUMNS.STATE')).toBeInTheDocument();
    expect(screen.getByText('INDEXES.STATE.PENDING_SCHEMAS')).toBeInTheDocument();
    expect(screen.getAllByText('—').length).toBeGreaterThanOrEqual(1);
  });

  it('renders correct status badges for each status', () => {
    const indexes = [
      createIndex({ indexId: 'sidx-1', name: 'Active Index', status: 'active' }),
      createIndex({ indexId: 'sidx-2', name: 'Pending Index', status: 'pending' }),
      createIndex({ indexId: 'sidx-3', name: 'Failed Index', status: 'failed' }),
      createIndex({ indexId: 'sidx-4', name: 'Deactivated Index', status: 'deactivated' }),
    ];
    mockUseSearchIndexes.mockReturnValue({ data: indexes, isLoading: false, error: null });

    render(<IndexList onSelectIndex={vi.fn()} />);

    expect(screen.getByText('Active Index')).toBeInTheDocument();
    expect(screen.getByText('Pending Index')).toBeInTheDocument();
    expect(screen.getByText('Failed Index')).toBeInTheDocument();
    expect(screen.getByText('Deactivated Index')).toBeInTheDocument();

    // Status badge i18n keys should be called
    expect(tCalls).toContain('INDEXES.STATUS.ACTIVE');
    expect(tCalls).toContain('INDEXES.STATUS.PENDING');
    expect(tCalls).toContain('INDEXES.STATUS.FAILED');
    expect(tCalls).toContain('INDEXES.STATUS.DEACTIVATED');
  });

  it('marks a system index and leaves a custom one unmarked', () => {
    // The card list drew both a System and a Custom badge. In the grid only the
    // system marker is drawn — absence means custom — so there is no
    // INDEXES.TYPE.CUSTOM lookup to assert, and asserting one would pin
    // presentation that no longer exists.
    const indexes = [
      createIndex({ indexId: 'sidx-1', name: 'System Index', isSystem: true }),
      createIndex({ indexId: 'sidx-2', name: 'Custom Index', isSystem: false }),
    ];
    mockUseSearchIndexes.mockReturnValue({ data: indexes, isLoading: false, error: null });

    render(<IndexList onSelectIndex={vi.fn()} />);

    expect(tCalls).toContain('INDEXES.TYPE.SYSTEM');
    // Exactly one system chip for two rows.
    expect(screen.getAllByText('INDEXES.TYPE.SYSTEM')).toHaveLength(1);
  });

  it('calls onSelectIndex when an index card is clicked', () => {
    const indexes = [createIndex({ indexId: 'sidx-1', name: 'Clickable Index' })];
    mockUseSearchIndexes.mockReturnValue({ data: indexes, isLoading: false, error: null });
    const onSelect = vi.fn();

    render(<IndexList onSelectIndex={onSelect} />);

    fireEvent.click(screen.getByText('Clickable Index'));
    expect(onSelect).toHaveBeenCalledWith('sidx-1');
  });

  it('handles paginated response format with items array', () => {
    const indexes = [createIndex({ indexId: 'sidx-1', name: 'Paginated Index' })];
    mockUseSearchIndexes.mockReturnValue({
      data: { items: indexes },
      isLoading: false,
      error: null,
    });

    render(<IndexList onSelectIndex={vi.fn()} />);

    expect(screen.getByText('Paginated Index')).toBeInTheDocument();
  });

  it('renders as a grid with translated column headers', () => {
    // Replaces an assertion on the card list's own title/empty strings. What
    // matters now is that it IS a grid and that its headers are translated.
    const indexes = [createIndex({ indexId: 'sidx-1', name: 'Some Index' })];
    mockUseSearchIndexes.mockReturnValue({ data: indexes, isLoading: false, error: null });

    render(<IndexList onSelectIndex={vi.fn()} />);

    expect(screen.getByRole('grid')).toBeInTheDocument();
    for (const key of [
      'INDEXES.COLUMNS.NAME',
      'INDEXES.COLUMNS.TYPE',
      'INDEXES.COLUMNS.STATUS',
      'INDEXES.COLUMNS.STORAGE',
      'INDEXES.COLUMNS.CREATED',
      'INDEXES.COLUMNS.UPDATED',
    ]) {
      expect(tCalls).toContain(key);
    }
    // The grid's accessible name still comes from the page's own title key.
    expect(tCalls).toContain('INDEXES.TITLE');
  });
});
