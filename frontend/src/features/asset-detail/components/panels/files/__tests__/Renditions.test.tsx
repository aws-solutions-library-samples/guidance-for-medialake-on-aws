/**
 * Files tab — a live source's renditions.
 *
 * The Renditions group (ordered playing, growing, latest end, removed last), the deck's
 * pills, the Technical table (shown for any representation with the shape, with the
 * per-channel detail and a Dialogue mark only when a channel declares dialogue), the
 * Provider details of any provider, and a derived asset's Origin renditions group.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/features/downloads', () => ({
  useDownloads: () => ({ download: vi.fn(), canDownload: true, canRestore: true }),
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => vi.fn(),
}));
vi.mock('../../../../api/namespace-catalog', () => ({
  useNamespaceFormats: () => new Map(),
}));
vi.mock('../../../../api/storageTiering', () => ({
  useAssetStorage: () => ({ data: undefined }),
}));
vi.mock('../../../../api/versions', () => ({
  useRepresentationVersions: () => ({ data: undefined, isLoading: false }),
  useRestoreRepresentationVersion: () => ({ mutate: vi.fn(), isPending: false }),
}));

import { FilesTab } from '../FilesTab';
import { orderRenditions, renditionName, renditionState } from '../deck-utils';
import {
  audioSummary,
  hasDialogue,
  providerFactRows,
  readTechnicalShape,
} from '../technical-model';
import type { Asset, AssetRepresentation, OriginSourceRendition } from '../../../../types';

function rendition(
  id: string,
  externalId: string,
  extra: Partial<AssetRepresentation> & { state?: string; end?: string; label?: string } = {}
): AssetRepresentation {
  const { state = 'stopped', end, label, ...rest } = extra;
  return {
    representationId: id,
    purposes: ['source/original'],
    version: 1,
    technical: {},
    components: [],
    sourceRendition: {
      externalId,
      label: label ?? null,
      state,
      timerange: end ? { start: '0', end } : null,
    },
    ...rest,
  } as AssetRepresentation;
}

const muxedTechnical = {
  general: { format: 'MPEG-TS', segmentDurationSeconds: 1.92 },
  video: {
    width: 1920,
    height: 1080,
    frameRate: 29.97,
    scanType: 'Progressive',
    codec: 'video/h264',
    bitRate: 5711200,
    componentId: 'comp-0000000a',
    providerFacts: { provider: 'tams', schema: 'tams.flow/1', data: { flow_id: '86430d89' } },
  },
  audio: [
    {
      samplingRate: 48000,
      channels: 2,
      language: 'en',
      default: true,
      channelsDetail: [
        { index: 0, position: 'L', content: 'dialogue', contentSource: 'declared' },
        { index: 1, position: 'R', contentSource: 'declared' },
      ],
    },
  ],
  text: [],
};

function visibleDecks(container: HTMLElement): string[] {
  return within(container)
    .queryAllByTestId(/^version-deck-(?!toggle|body)/)
    .map((el) => el.getAttribute('data-testid')!.replace('version-deck-', ''));
}

describe('rendition helpers', () => {
  it('names a rendition by its label, else its short external id', () => {
    expect(renditionName(rendition('r1', 'aedfa17e-0000', { label: 'Programme' }))).toBe(
      'Programme'
    );
    expect(renditionName(rendition('r1', 'aedfa17e-0000-1111'))).toBe('aedfa17e');
  });

  it('reads a removed rendition as removed whatever it last was', () => {
    expect(renditionState(rendition('r1', 'x', { state: 'growing', status: 'removed' }))).toBe(
      'removed'
    );
    expect(renditionState(rendition('r1', 'x', { state: 'descriptive' }))).toBe('descriptive');
  });

  it('orders playing, growing, latest end, removed last', () => {
    const reps = [
      rendition('removed', 'e', { state: 'growing', status: 'removed', end: '900' }),
      rendition('old', 'a', { end: '100' }),
      rendition('new', 'b', { end: '500' }),
      rendition('growing', 'c', { state: 'growing', end: '50' }),
      rendition('playing', 'd', { end: '10' }),
    ];
    expect(orderRenditions(reps, 'd').map((r) => r.representationId)).toEqual([
      'playing',
      'growing',
      'new',
      'old',
      'removed',
    ]);
  });
});

describe('technical model', () => {
  it('reads video as one object and audio as a list', () => {
    const shape = readTechnicalShape(muxedTechnical);
    expect(shape?.video?.width).toBe(1920);
    expect(shape?.audio).toHaveLength(1);
    expect(audioSummary(shape!.audio![0])).toBe('48 kHz · 2 ch · L R');
  });

  it('marks dialogue only when a channel declares it, never from a centre position', () => {
    expect(hasDialogue(muxedTechnical.audio[0] as never)).toBe(true);
    expect(
      hasDialogue({
        channels: 6,
        channelsDetail: [{ index: 2, position: 'C', contentSource: 'declared' }],
      })
    ).toBe(false);
  });

  it('has no shape for a representation without video, audio or text', () => {
    expect(readTechnicalShape({ width: 320 })).toBeNull();
  });

  it('renders any provider facts as key/value rows', () => {
    expect(
      providerFactRows({ provider: 'stub', schema: 'stub.thing/1', data: { feed_id: 'f-1' } })
    ).toEqual([['Feed Id', 'f-1']]);
  });
});

describe('FilesTab renditions group', () => {
  afterEach(cleanup);

  const asset = {
    assetId: 'ast-1',
    sourceRenditions: {
      revision: 2,
      playingExternalId: 'ext-play',
      representationCount: 3,
      removedCount: 1,
    },
    representations: [
      rendition('rep-rend-removed', 'ext-gone', { status: 'removed' }),
      rendition('rep-rend-play', 'ext-play', {
        state: 'growing',
        technical: muxedTechnical,
        purposes: ['source/original', 'proxy/viewing'],
        originalSource: { provider: 'source', connectorId: 'c-1', classifiedAs: 'proxy/viewing' },
      }),
      rendition('rep-rend-desc', 'ext-desc', { state: 'descriptive' }),
      rendition('rep-rend-stopped', 'ext-stopped', { state: 'stopped', end: '600000000000' }),
      {
        representationId: 'rep-thumb',
        purposes: ['still/thumbnail'],
        version: 1,
        technical: {},
        components: [],
      } as AssetRepresentation,
    ],
  } as unknown as Asset;

  it('groups the renditions in order, with the playing pill on the playing one', () => {
    render(<FilesTab asset={asset} />);
    const group = screen.getByTestId('files-renditions-group');
    expect(visibleDecks(group)).toEqual([
      'rep-rend-play',
      'rep-rend-stopped',
      'rep-rend-desc',
      'rep-rend-removed',
    ]);
    expect(screen.getByTestId('deck-rendition-playing-rep-rend-play')).toBeInTheDocument();
    expect(screen.queryByTestId('deck-rendition-playing-rep-rend-desc')).toBeNull();
    expect(screen.getByTestId('deck-rendition-state-rep-rend-removed')).toHaveTextContent(
      'DETAIL.SHELL.FILES.RENDITIONS.REMOVED'
    );
    // A rendition holds no managed bytes: no Download on its deck.
    expect(screen.queryByTestId('deck-download-rep-rend-play')).toBeNull();
    expect(screen.getByTestId('deck-download-rep-thumb')).toBeInTheDocument();
  });

  it('puts the original marker on the rendition with the provenance stamp only', () => {
    // A stopped run is source/original too, but it is not THE original.
    render(<FilesTab asset={asset} />);
    expect(screen.getByTestId('deck-original-rep-rend-play')).toBeInTheDocument();
    expect(screen.queryByTestId('deck-original-rep-rend-stopped')).toBeNull();
    expect(screen.queryByTestId('deck-original-rep-rend-desc')).toBeNull();
  });

  it('narrows to the renditions with the group chip', async () => {
    render(<FilesTab asset={asset} />);
    await userEvent.click(screen.getByTestId('panel-chip-__renditions__'));
    expect(screen.queryByTestId('version-deck-rep-thumb')).toBeNull();
    expect(screen.getByTestId('version-deck-rep-rend-play')).toBeInTheDocument();
  });

  it('shows the Technical table, channel detail and provider details when opened', async () => {
    render(<FilesTab asset={asset} />);
    await userEvent.click(screen.getByTestId('version-deck-toggle-rep-rend-play'));
    const table = screen.getByTestId('technical-table');
    expect(within(table).getByTestId('technical-row-video')).toHaveTextContent(
      '1920×1080 · 29.97 fps · progressive'
    );
    expect(within(table).getByTestId('technical-dialogue')).toBeInTheDocument();
    await userEvent.click(within(table).getByTestId('technical-channels-toggle'));
    expect(within(table).getByTestId('technical-channels')).toHaveTextContent(
      'DETAIL.SHELL.FILES.TECHNICAL.DECLARED'
    );
    expect(within(table).getByTestId('provider-details')).toHaveTextContent('tams.flow/1');
  });

  it('shows the Technical table on a probed file too', async () => {
    const file = {
      assetId: 'ast-2',
      representations: [
        {
          representationId: 'rep-orig',
          purposes: ['source/original'],
          version: 1,
          technical: muxedTechnical,
          components: [],
        },
      ],
    } as unknown as Asset;
    render(<FilesTab asset={file} />);
    await userEvent.click(screen.getByTestId('version-deck-toggle-rep-orig'));
    expect(screen.getByTestId('technical-table')).toBeInTheDocument();
  });
});

describe('FilesTab origin renditions', () => {
  afterEach(cleanup);

  it('lists the origin renditions read-only with covers and made-from marks', () => {
    const covering = {
      ...rendition('rep-rend-a', 'ext-a', { end: '900' }),
      coversRange: true,
      madeFrom: true,
    } as OriginSourceRendition;
    const outside = {
      ...rendition('rep-rend-b', 'ext-b', { end: '100' }),
      coversRange: false,
      madeFrom: false,
    } as OriginSourceRendition;
    const derived = {
      assetId: 'ast-derived',
      representations: [],
      originSourceRenditions: {
        originAssetId: 'ast-origin',
        playingExternalId: 'ext-a',
        representations: [outside, covering],
      },
    } as unknown as Asset;
    render(<FilesTab asset={derived} />);
    const group = screen.getByTestId('files-origin-renditions-group');
    expect(visibleDecks(group)).toEqual(['rep-rend-a', 'rep-rend-b']);
    expect(screen.getByTestId('deck-rendition-covers-rep-rend-a')).toHaveTextContent(
      'DETAIL.SHELL.FILES.RENDITIONS.COVERS'
    );
    expect(screen.getByTestId('deck-rendition-covers-rep-rend-b')).toHaveTextContent(
      'DETAIL.SHELL.FILES.RENDITIONS.OUTSIDE'
    );
    expect(screen.getByTestId('deck-rendition-made-from-rep-rend-a')).toBeInTheDocument();
    expect(screen.queryByTestId('deck-rendition-made-from-rep-rend-b')).toBeNull();
    expect(screen.getByTestId('files-open-origin')).toBeInTheDocument();
  });
});
