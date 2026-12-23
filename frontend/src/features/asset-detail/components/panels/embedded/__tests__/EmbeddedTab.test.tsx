/**
 * EmbeddedTab + browser modal — Component Tests.
 *
 * Cards from the one-call summary (verbatim ★ paths), source chip switching,
 * more-fields pill → modal, modal search re-query + load-more + copy, and the
 * export builders.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));

const summaryMock = vi.fn();
const fetchNextPage = vi.fn();
const registryMock = vi.fn<
  (
    assetId: string,
    repId: string | undefined,
    options: { q: string },
    enabled: boolean
  ) => Record<string, unknown>
>(() => ({
  data: undefined,
  isLoading: false,
  hasNextPage: false,
  isFetchingNextPage: false,
  fetchNextPage,
}));
vi.mock('../../../../api/embedded', () => ({
  useAssetEmbedded: (assetId: string) => summaryMock(assetId),
  useEmbeddedRegistry: (
    assetId: string,
    repId: string | undefined,
    options: { q: string },
    enabled: boolean
  ) => registryMock(assetId, repId, options, enabled),
}));

import { EmbeddedTab } from '../EmbeddedTab';
import {
  registryToCsv,
  registryToJson,
  embeddedFieldLabel,
  embeddedFieldValue,
  embeddedGroupMatches,
} from '../embedded-model';

const writeText = vi.fn().mockResolvedValue(undefined);
Object.defineProperty(navigator, 'clipboard', {
  configurable: true,
  value: { writeText },
});

const reps = [
  {
    repId: 'rep-proxy',
    purposes: ['proxy/viewing'],
    file: { version: 3, sizeBytes: 612, structure: 'single_file' },
    groups: [
      {
        standard: 'MediaInfo',
        count: 42,
        keyFields: { 'Video.Format_Profile': 'High@L3.1', 'Video.FrameRate': '23.976' },
      },
      { standard: 'EXIF', count: 186, keyFields: { 'GPS.Latitude': '58.9701 N' } },
    ],
  },
  {
    repId: 'rep-master',
    purposes: ['source/original'],
    file: { version: 1, sizeBytes: null, structure: 'multi_track_package' },
    groups: [{ standard: 'MediaInfo', count: 12, keyFields: { Container: 'IMF' } }],
  },
];

afterEach(() => {
  cleanup();
  summaryMock.mockReset();
  registryMock.mockClear();
  writeText.mockClear();
});

describe('EmbeddedTab', () => {
  it('groups pinned fields into Container, Video, and Audio categories', () => {
    summaryMock.mockReturnValue({ data: reps, isLoading: false });
    render(<EmbeddedTab assetId="ast-1" />);

    expect(screen.getByTestId('embedded-category-container')).toBeInTheDocument();
    expect(screen.getByTestId('embedded-category-video')).toBeInTheDocument();
    expect(screen.queryByTestId('embedded-category-audio')).toBeNull();
    expect(screen.getByText('Format Profile')).toHaveAttribute(
      'title',
      'MediaInfo · Video.Format_Profile'
    );
    expect(screen.getByText(/VISIBLE_FIELDS 2/)).toBeInTheDocument();
    expect(screen.queryByTestId(/morepill-/)).toBeNull();
  });

  it('switches cards via source chips', async () => {
    summaryMock.mockReturnValue({ data: reps, isLoading: false });
    render(<EmbeddedTab assetId="ast-1" />);

    await userEvent.click(screen.getByRole('button', { name: 'Original v1' }));
    expect(screen.getByText('Container')).toBeInTheDocument();
    expect(screen.queryByTestId('embedded-category-video')).toBeNull();
  });

  it('defaults to the in-player representation when it has metadata', () => {
    summaryMock.mockReturnValue({ data: reps, isLoading: false });
    render(<EmbeddedTab assetId="ast-1" inPlayerRepId="rep-master" />);

    expect(screen.getByText('Container')).toBeInTheDocument();
    expect(screen.queryByTestId('embedded-category-video')).toBeNull();
  });

  it('falls back to the first representation with metadata', () => {
    summaryMock.mockReturnValue({
      data: [{ ...reps[0], groups: [] }, reps[1]],
      isLoading: false,
    });
    render(<EmbeddedTab assetId="ast-1" inPlayerRepId="rep-proxy" />);

    expect(screen.getByText('Container')).toBeInTheDocument();
  });

  it('opens the browser only from the single Browse all action', async () => {
    summaryMock.mockReturnValue({ data: reps, isLoading: false });
    render(<EmbeddedTab assetId="ast-1" />);

    expect(registryMock).toHaveBeenLastCalledWith('ast-1', undefined, expect.anything(), false);
    expect(screen.queryByTestId(/morepill-/)).toBeNull();

    await userEvent.click(screen.getByRole('button', { name: /BROWSE_ALL/ }));
    expect(screen.getByTestId('embedded-browser-modal')).toBeInTheDocument();
    expect(registryMock).toHaveBeenLastCalledWith(
      'ast-1',
      'rep-proxy',
      expect.objectContaining({ q: '' }),
      true
    );
  });

  it('renders modal rows, re-queries on search, and loads more via the cursor', async () => {
    summaryMock.mockReturnValue({ data: reps, isLoading: false });
    registryMock.mockReturnValue({
      data: {
        pages: [
          {
            version: 3,
            totalFields: 240,
            groups: [{ standard: 'EXIF', count: 240 }],
            items: [{ standard: 'EXIF', path: 'GPS.Latitude', value: '58.9701 N' }],
            pagination: { nextCursor: 'c2', hasMore: true, pageSize: 200 },
          },
        ],
      },
      isLoading: false,
      hasNextPage: true,
      isFetchingNextPage: false,
      fetchNextPage,
    });
    render(<EmbeddedTab assetId="ast-1" />);
    await userEvent.click(screen.getByRole('button', { name: /BROWSE_ALL/ }));

    const registryGroup = screen.getByTestId('registry-group-EXIF');
    expect(registryGroup).toBeInTheDocument();
    expect(registryGroup.textContent).toContain('GPS.Latitude');
    expect(registryGroup.textContent).toContain('58.9701 N');

    await userEvent.type(screen.getByRole('textbox', { name: /SEARCH_ALL_PLACEHOLDER/ }), 'gps');
    expect(registryMock).toHaveBeenLastCalledWith(
      'ast-1',
      'rep-proxy',
      expect.objectContaining({ q: 'gps' }),
      true
    );

    await userEvent.click(screen.getByRole('button', { name: /LOAD_MORE/ }));
    expect(fetchNextPage).toHaveBeenCalled();

    await userEvent.click(screen.getByRole('button', { name: /COPY_VALUE GPS\.Latitude/ }));
    expect(writeText).toHaveBeenCalledWith('58.9701 N');
    expect(screen.getByText('DETAIL.SHELL.EMBEDDED.COPIED')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: /CLOSE_BROWSER/ }));
    expect(screen.queryByTestId('embedded-browser-modal')).not.toBeInTheDocument();
  });

  it('renders honest empty and error states', () => {
    summaryMock.mockReturnValue({ data: [], isLoading: false });
    render(<EmbeddedTab assetId="ast-1" />);
    expect(screen.getByTestId('embedded-empty')).toBeInTheDocument();
    cleanup();

    summaryMock.mockReturnValue({ data: undefined, isLoading: false, isError: true });
    render(<EmbeddedTab assetId="ast-1" />);
    expect(screen.getByTestId('embedded-error')).toBeInTheDocument();
  });
});

describe('export builders + filter', () => {
  const items = [
    { standard: 'EXIF', path: 'GPS.Lat', value: '58.97 "N"' },
    { standard: 'XMP', path: 'Rating', value: '4' },
  ];

  it('builds RFC-4180 CSV (quotes doubled) and pretty JSON', () => {
    const csv = registryToCsv(items);
    expect(csv.split('\n')[0]).toBe('standard,path,value');
    expect(csv).toContain('"58.97 ""N"""');
    expect(JSON.parse(registryToJson(items))).toHaveLength(2);
  });

  it('filters groups by standard, path, and value', () => {
    const group = { standard: 'EXIF', count: 10, keyFields: { 'GPS.Lat': '58.97' } };
    expect(embeddedGroupMatches(group, '')).toBe(true);
    expect(embeddedGroupMatches(group, 'exif')).toBe(true);
    expect(embeddedGroupMatches(group, 'gps')).toBe(true);
    expect(embeddedGroupMatches(group, '58.9')).toBe(true);
    expect(embeddedGroupMatches(group, 'codec')).toBe(false);
  });

  it('humanizes pinned technical keys and shows values by runtime type', () => {
    // A raw tag is labelled by its humanized leaf, whatever the tag is called.
    expect(embeddedFieldLabel('Video.FileSizeBytes')).toBe('File Size Bytes');
    // A raw tag has no catalog field: text stays as written, a real number is grouped.
    expect(embeddedFieldValue('612000000')).toBe('612000000');
    expect(embeddedFieldValue('90')).toBe('90');
    expect(embeddedFieldValue(1048576)).toBe('1,048,576');
    // Two numbers joined by `x` read as dimensions, whatever the tag is called.
    expect(embeddedFieldValue('1920x1080')).toBe('1920 × 1080');
    expect(embeddedFieldValue('1280 × 720')).toBe('1280 × 720');
  });
});
