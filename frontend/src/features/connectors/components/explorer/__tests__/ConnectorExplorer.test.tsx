/**
 * ConnectorExplorer + RegistrationStatusCell tests.
 *
 * The explorer is still S3's in this step and reads the S3 settings from `config`
 * itself; its path management edits the key filter's two lists, `include` and
 * `exclude` (a key is ingested when it matches an include pattern, or include is
 * empty, and no exclude pattern).
 */

import { describe, it, expect, afterEach, vi } from 'vitest';
import { render, cleanup, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { Connector } from '../../../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: { defaultValue?: string }) => opts?.defaultValue ?? key,
  }),
}));

const mockFetchNextPage = vi.fn();
const mockManagePrefix = vi.fn();
const registrationUris: string[] = [];
let mockPages: unknown[] = [];
let mockHasNextPage = false;
let mockRegStatus = 'pending';

vi.mock('@/features/connectors/api', () => ({
  useExplorerObjectsInfinite: () => ({
    data: { pages: mockPages },
    isLoading: false,
    isFetchingNextPage: false,
    hasNextPage: mockHasNextPage,
    fetchNextPage: mockFetchNextPage,
  }),
  useRegistrationStatus: (_connectorId: string, storageUri: string) => {
    registrationUris.push(storageUri);
    return { data: { status: mockRegStatus }, isLoading: false };
  },
  useCreateFolder: () => ({ mutate: vi.fn(), isPending: false }),
  useManagePrefix: () => ({ mutate: mockManagePrefix, isPending: false }),
}));

import { ConnectorExplorer } from '../ConnectorExplorer';

const CONNECTOR = {
  connectorId: 'c1',
  connectorType: 's3',
  config: {
    bucketName: 'my-bucket',
    uploadPermission: 'read_write',
    prefixFilter: { include: ['media/videos/'], exclude: [] },
  },
  capabilities: ['browse', 'sync', 'upload'],
  ownership: 'customer',
} as unknown as Connector;

const READ_ONLY = {
  ...CONNECTOR,
  config: { ...CONNECTOR.config, uploadPermission: 'read_only' },
} as Connector;

const FOLDER_PAGE = {
  folders: [
    { prefix: 'media/videos/', name: 'videos' },
    { prefix: 'media/raw/', name: 'raw' },
  ],
  objects: [],
  hasMore: false,
  nextToken: null,
};

afterEach(() => {
  cleanup();
  mockPages = [];
  mockHasNextPage = false;
  mockRegStatus = 'pending';
  registrationUris.length = 0;
  mockManagePrefix.mockReset();
});

describe('ConnectorExplorer', () => {
  it('renders folders and objects from the page data', () => {
    mockPages = [
      {
        folders: [{ prefix: 'media/videos/', name: 'videos' }],
        objects: [
          {
            key: 'media/clip.mp4',
            name: 'clip.mp4',
            size: 2048,
            storageClass: 'STANDARD',
            lastModified: '',
            etag: '',
          },
        ],
        hasMore: false,
        nextToken: null,
      },
    ];
    render(<ConnectorExplorer connector={CONNECTOR} />);
    expect(screen.getByText('videos/')).toBeInTheDocument();
    expect(screen.getByText('clip.mp4')).toBeInTheDocument();
  });

  it('shows an empty state when the prefix has no entries', () => {
    mockPages = [{ folders: [], objects: [], hasMore: false, nextToken: null }];
    render(<ConnectorExplorer connector={CONNECTOR} />);
    expect(screen.getByText('CONNECTORS.EXPLORER.EMPTY')).toBeInTheDocument();
  });

  it('shows the read-write path-management controls only when readWrite', () => {
    mockPages = [{ folders: [], objects: [], hasMore: false, nextToken: null }];
    const { rerender } = render(<ConnectorExplorer connector={CONNECTOR} readWrite={false} />);
    expect(screen.queryByText('CONNECTORS.EXPLORER.CREATE_FOLDER')).not.toBeInTheDocument();
    expect(screen.queryByText('CONNECTORS.EXPLORER.INCLUDE_PREFIX')).not.toBeInTheDocument();
    rerender(<ConnectorExplorer connector={CONNECTOR} readWrite />);
    expect(screen.getByText('CONNECTORS.EXPLORER.CREATE_FOLDER')).toBeInTheDocument();
    expect(screen.getByText('CONNECTORS.EXPLORER.INCLUDE_PREFIX')).toBeInTheDocument();
    expect(screen.getByText('CONNECTORS.EXPLORER.EXCLUDE_PREFIX')).toBeInTheDocument();
  });

  it('offers folder creation only to a connector that may write to its bucket', () => {
    mockPages = [{ folders: [], objects: [], hasMore: false, nextToken: null }];
    render(<ConnectorExplorer connector={READ_ONLY} readWrite />);

    expect(screen.queryByText('CONNECTORS.EXPLORER.CREATE_FOLDER')).not.toBeInTheDocument();
    // The key filter is the connector's own setting: still managed.
    expect(screen.getByText('CONNECTORS.EXPLORER.INCLUDE_PREFIX')).toBeInTheDocument();
  });

  it('adds the current prefix to the include list, and to the exclude list', async () => {
    const user = userEvent.setup();
    mockPages = [FOLDER_PAGE];
    render(<ConnectorExplorer connector={CONNECTOR} readWrite />);

    await user.click(screen.getByText('raw/'));
    await user.click(screen.getByText('CONNECTORS.EXPLORER.INCLUDE_PREFIX'));
    await user.click(screen.getByText('CONNECTORS.EXPLORER.EXCLUDE_PREFIX'));

    expect(mockManagePrefix.mock.calls.map((call) => call[0])).toEqual([
      { connectorId: 'c1', action: 'add', prefix: 'media/raw/', list: 'include' },
      { connectorId: 'c1', action: 'add', prefix: 'media/raw/', list: 'exclude' },
    ]);
  });

  it('takes an included prefix off the include list', async () => {
    const user = userEvent.setup();
    mockPages = [FOLDER_PAGE];
    render(<ConnectorExplorer connector={CONNECTOR} readWrite />);

    await user.click(screen.getByText('videos/'));
    await user.click(screen.getByText('CONNECTORS.EXPLORER.STOP_INCLUDING_PREFIX'));

    expect(mockManagePrefix.mock.calls[0]![0]).toEqual({
      connectorId: 'c1',
      action: 'remove',
      prefix: 'media/videos/',
      list: 'include',
    });
  });

  it('shows Load more when there are more pages', () => {
    mockPages = [{ folders: [], objects: [], hasMore: true, nextToken: 'tok' }];
    mockHasNextPage = true;
    render(<ConnectorExplorer connector={CONNECTOR} />);
    expect(screen.getByText('CONNECTORS.EXPLORER.LOAD_MORE')).toBeInTheDocument();
  });

  it('renders a registration status pill per object row, for the object in its bucket', () => {
    mockRegStatus = 'registered';
    mockPages = [
      {
        folders: [],
        objects: [
          {
            key: 'a.mp4',
            name: 'a.mp4',
            size: 1,
            storageClass: 'STANDARD',
            lastModified: '',
            etag: '',
          },
        ],
        hasMore: false,
        nextToken: null,
      },
    ];
    render(<ConnectorExplorer connector={CONNECTOR} />);
    // The status pill renders the resolved label (mock returns the defaultValue = raw status).
    expect(screen.getByText('registered')).toBeInTheDocument();
    expect(registrationUris).toContain('s3://my-bucket/a.mp4');
  });
});
