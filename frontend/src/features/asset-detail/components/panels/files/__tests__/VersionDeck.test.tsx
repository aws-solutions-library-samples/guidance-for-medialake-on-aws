/**
 * VersionDeck — Component Tests
 *
 * Deck render matrix (pills, spec grid, in-player), lazy history fan,
 * restore flow (copy-forward), technical details, and URI copy actions.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { formatDateTime } from '@/shared/utils/format';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

// Namespace-aware: a component that asks for no namespace cannot resolve the deck's
// `DETAIL.*` keys at runtime (the default namespace is not `assets`), and rendered raw
// keys on a test deployment once. Such a lookup is marked, so a test reading the text fails.
vi.mock('@/i18n', () => ({
  useI18n: (ns?: string | string[]) => ({
    t: (key: string, vars?: Record<string, unknown>) => {
      const text = vars ? `${key} ${Object.values(vars).join(' ')}` : key;
      return ns === undefined && !key.includes(':') ? `NO_NAMESPACE ${text}` : text;
    },
  }),
}));

const versionsMock = vi.fn();
const restoreMutate = vi.fn();
vi.mock('../../../../api/versions', () => ({
  useRepresentationVersions: (assetId: string, repId: string, enabled: boolean) =>
    versionsMock(assetId, repId, enabled),
  useRestoreRepresentationVersion: () => ({ mutate: restoreMutate, isPending: false }),
}));

const { toastSuccess, toastError } = vi.hoisted(() => ({
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/primitives')>();
  return { ...actual, toast: { ...actual.toast, success: toastSuccess, error: toastError } };
});

const assetPermissions = { canUpdate: true };
const tieringPermissions = { canTier: true, canRetrieve: true };
vi.mock('@/authorization', () => ({
  useAssetPermissions: () => assetPermissions,
  useStorageTieringPermissions: () => tieringPermissions,
}));
vi.mock('../../../../api/storageTiering', () => ({
  useAssetStorage: () => ({ data: undefined }),
}));

const downloadMock = vi.fn();
const downloadPermissions = { canDownload: true };
vi.mock('@/features/downloads', () => ({
  useDownloads: () => ({
    download: downloadMock,
    canDownload: downloadPermissions.canDownload,
    canRestore: true,
  }),
}));

import { VersionDeck } from '../VersionDeck';
import { useAssetDetailActions, usePlaybackSelection } from '../../../../store/assetDetailStore';
import {
  humanizePurpose,
  displayPurpose,
  specEntries,
  inPlayerRepresentationId,
  compactBytes,
  deckName,
  reframeClipWindow,
  reframeRatio,
  stemName,
} from '../deck-utils';
import type { AssetRepresentation } from '../../../../types';

const rep: AssetRepresentation = {
  representationId: 'rep-proxy',
  purposes: ['proxy/viewing'],
  sizeBytes: 612_000_000,
  currentVersionId: 'ver-3',
  technical: { codec: 'H.264', resolution: '1280x720' },
  effectiveStorageStatus: 'available',
  originalSource: null,
  components: [
    {
      componentId: 'comp-1',
      kind: 'video',
      format: 'mp4',
      locations: [
        {
          locationId: 'loc-1',
          provider: 's3',
          uri: 's3://bucket/proxy.mp4',
          storageClass: 'STANDARD',
        },
      ],
    },
  ],
};

afterEach(() => {
  cleanup();
  versionsMock.mockReset();
  restoreMutate.mockReset();
  toastSuccess.mockReset();
  toastError.mockReset();
  downloadMock.mockReset();
  downloadPermissions.canDownload = true;
  assetPermissions.canUpdate = true;
});

/** Press Restore on a row, then confirm in the dialog. */
async function restoreAndConfirm(button: HTMLElement) {
  await userEvent.click(button);
  await userEvent.click(await screen.findByTestId('restore-version-confirm'));
}

/** A version row, in the shape the API returns (storage order ascending). */
function ver(n: number, extra: Record<string, unknown> = {}, current = false) {
  return {
    versionId: `ver-${n}`,
    label: `v${n}`,
    orderKey: `k${String(n).padStart(3, '0')}`,
    current,
    restorable: true,
    ...extra,
  };
}

function arrangeHistory(data: unknown = undefined, isLoading = false) {
  versionsMock.mockReturnValue({ data, isLoading });
}

/**
 * Decks are collapsed by default (the header is the scannable identity line), so
 * anything below it has to be disclosed first.
 */
async function expandDeck(repId = 'rep-proxy') {
  await userEvent.click(screen.getByTestId(`version-deck-toggle-${repId}`));
}

async function openTechnicalDetails() {
  await userEvent.click(screen.getByText('DETAIL.SHELL.FILES.TECHNICAL_DETAILS'));
}

describe('helpers', () => {
  it('humanizes purposes and picks the display purpose', () => {
    expect(humanizePurpose('proxy/viewing')).toBe('Viewing Proxy');
    // displayPurpose prefers anything OVER source/original, because a deck named
    // "Original" for a representation that is also the viewing proxy hides the
    // more useful fact.
    expect(displayPurpose(['source/original', 'proxy/viewing'])).toBe('proxy/viewing');
    expect(displayPurpose(['source/original'])).toBe('source/original');
    // An unregistered purpose is title-cased rather than blanked: it looks
    // slightly wrong, which reads as a gap in the label list rather than a broken
    // page.
    expect(humanizePurpose('future/shape')).toBe('Future Shape');
  });

  it('formats size-ish technical keys as humanized byte sizes', () => {
    const labels = { size: 'Size' };
    expect(specEntries({ size_bytes: 300 }, labels)).toEqual([['Size', '300 B']]);
    expect(specEntries({ sizeBytes: 612_000_000 }, labels)).toEqual([['Size', '583.65 MB']]);
    expect(specEntries({ size: 1_288_490_189 }, labels)).toEqual([['Size', '1.2 GB']]);
    expect(specEntries({ file_size_bytes: '612000000' }, labels)).toEqual([['Size', '583.65 MB']]);
    // Non-numeric size values fall through untouched.
    expect(specEntries({ size_bytes: 'unknown' }, labels)).toEqual([['Size Bytes', 'unknown']]);
    // Non-size keys are untouched.
    expect(specEntries({ codec: 'H.264' }, labels)).toEqual([['Codec', 'H.264']]);
  });

  it('labels a STRINGIFIED byte count as a size too', () => {
    // The value renders as a size either way, so gating the label on the raw type
    // would have put `Size Bytes` next to a neighbouring `Size` for no reason the
    // reader can see.
    expect(specEntries({ size_bytes: '612000000' }, { size: 'Size' })).toEqual([
      ['Size', '583.65 MB'],
    ]);
  });

  it('falls back to the field name when no translated size label is supplied', () => {
    // The helper never invents an untranslated English word of its own.
    expect(specEntries({ size_bytes: 300 })).toEqual([['Size Bytes', '300 B']]);
  });

  it('returns every technical entry, not only the first six', () => {
    const technical = {
      codec: 'H.264',
      width: 1920,
      height: 1080,
      frame_rate: 25,
      bitrate: 8_000_000,
      sample_rate: 48_000,
      channels: 2,
      container: 'mp4',
      nested: { ignored: true },
    };
    const keys = specEntries(technical).map(([key]) => key);
    expect(keys).toHaveLength(8);
    expect(keys.slice(-2)).toEqual(['Channels', 'Container']);
  });

  it('formats spec values through the shared field-value formatter', () => {
    // The whole point of the shared util: a probe's raw numbers become readable
    // instead of arriving as bare digits.
    expect(specEntries({ bitrate: 8_000_000 })).toEqual([['Bitrate', '8.0 Mbps']]);
    expect(specEntries({ sample_rate: 48_000 })).toEqual([['Sample Rate', '48 kHz']]);
    expect(specEntries({ frame_count: 1_048_576 })).toEqual([['Frame Count', '1,048,576']]);
    // Pixel dimensions stay ungrouped — they are compared digit for digit
    // against probe output, where `1,080` would read as a different number.
    expect(specEntries({ height: 1080 })).toEqual([['Height', '1080']]);
  });

  it('titles a stem deck with its stem name', () => {
    // Every stem shares `stem/audio`, so without the name three stems of one
    // separation were three decks titled "Audio Stem".
    const purpose = humanizePurpose('stem/audio');
    expect(deckName(['stem/audio'], { stem: 'dialogue' })).toBe(`${purpose} · dialogue`);
    expect(deckName(['stem/audio'], { stem: '  music_fx ' })).toBe(`${purpose} · music_fx`);
    // No stem name (blank, absent or not a string): the purpose alone, as before.
    expect(deckName(['stem/audio'], { stem: '   ' })).toBe(purpose);
    expect(deckName(['stem/audio'], { stem: 3 })).toBe(purpose);
    expect(deckName(['proxy/viewing'], undefined)).toBe('Viewing Proxy');
    expect(stemName({ mediaType: 'audio' })).toBeNull();
  });

  it('names a reframed deck by its aspect ratio', () => {
    expect(deckName(['proxy/reframe'], { reframe: { aspectRatio: '9x16' } })).toBe(
      'Reframed Copy · 9:16'
    );
    expect(deckName(['proxy/reframe'], { aspectRatio: '1x1' })).toBe('Reframed Copy · 1:1');
    expect(deckName(['proxy/reframe'], { codec: 'H264' })).toBe('Reframed Copy');
    expect(reframeRatio({ reframe: { aspectRatio: 3 } })).toBeNull();
    expect(reframeRatio(undefined)).toBeNull();
  });

  it("keeps a segment rendition's window out of the title and reads it for the pill", () => {
    // The identity row never wraps: "Reframed Copy · 9:16 · 00:03–00:05" truncated to
    // "Reframed Copy · …" in the 300 px rail, hiding the one thing that told a 2.5 s
    // clip from the whole-asset rendition. The window is a pill on the state row.
    const technical = { reframe: { aspectRatio: '9x16', clip: { startMs: 3000, endMs: 5500 } } };
    expect(deckName(['proxy/reframe'], technical)).toBe('Reframed Copy · 9:16');
    expect(reframeClipWindow(technical)).toBe('00:03–00:05');
    expect(reframeClipWindow({ reframe: { clip: { startMs: 3_600_000, endMs: 3_605_000 } } })).toBe(
      '1:00:00–1:00:05'
    );
    // The asset read path serialises DynamoDB numbers as strings; still a window.
    expect(reframeClipWindow({ reframe: { clip: { startMs: '6000', endMs: '7500' } } })).toBe(
      '00:06–00:07'
    );
    // No window, or a malformed one: no pill.
    expect(reframeClipWindow({ reframe: { aspectRatio: '9x16' } })).toBeNull();
    expect(reframeClipWindow({ reframe: { clip: { startMs: 5500, endMs: 3000 } } })).toBeNull();
    expect(reframeClipWindow({ reframe: { clip: { startMs: 'soon', endMs: 5500 } } })).toBeNull();
    expect(reframeClipWindow(undefined)).toBeNull();
  });

  it('shows the identity-row size with three significant figures', () => {
    // `507.73 KB` pushed the title to "Reframed Copy · …" in the rail.
    expect(compactBytes(507_730)).toBe('496 KB'); // 495.83 KB, rounded
    expect(compactBytes(819_200)).toBe('800 KB');
    expect(compactBytes(2_621_440)).toBe('2.5 MB');
    expect(compactBytes(1_384_120)).toBe('1.32 MB');
    expect(compactBytes(1_073_741_824)).toBe('1 GB');
    expect(compactBytes(300)).toBe('300 B');
    expect(compactBytes(0)).toBe('0 B');
  });

  it('leaves out keys the deck already shows elsewhere', () => {
    expect(specEntries({ stem: 'vocals', codec: 'pcm' }, {}, ['stem'])).toEqual([['Codec', 'pcm']]);
  });
});

describe('VersionDeck', () => {
  it('keeps identity in the always-visible header and detail behind the disclosure', () => {
    arrangeHistory();
    render(
      <VersionDeck
        assetId="ast-1"
        rep={{
          ...rep,
          originalSource: { provider: 's3', connectorId: 'conn-42', classifiedAs: 'original' },
          // A lifecycle rule moved the file offline: the class says so, the status stays
          // `available` (one classification for every reader).
          components: [
            {
              componentId: 'comp-1',
              locations: [
                { locationId: 'loc-1', storageClass: 'GLACIER', storageStatus: 'available' },
              ],
            },
          ],
        }}
        inPlayer
      />
    );

    // Identity — readable without opening anything.
    expect(screen.getByText('Viewing Proxy')).toBeInTheDocument();
    expect(screen.getByText('DETAIL.SHELL.FILES.ORIGINAL')).toBeInTheDocument(); // ⭑ pill
    expect(screen.getByText('DETAIL.SHELL.FILES.TIER_OFFLINE')).toBeInTheDocument(); // 🧊 pill
    expect(screen.getByText('DETAIL.SHELL.FILES.IN_PLAYER')).toBeInTheDocument();
    // No version label until the version list has loaded: the asset read carries
    // only an id, and a label is a position the list computes.
    expect(screen.queryByText('v3')).not.toBeInTheDocument();

    // Detail — not rendered until disclosed. Internal ids and URIs belong to
    // the explicit Technical details disclosure rather than the scan row.
    expect(screen.getByTestId('version-deck-toggle-rep-proxy')).toHaveAttribute(
      'aria-expanded',
      'false'
    );
    expect(screen.queryByText('H.264')).not.toBeInTheDocument();
    expect(screen.queryByText('rep-proxy')).not.toBeInTheDocument();
    expect(versionsMock).toHaveBeenCalledWith('ast-1', 'rep-proxy', false);
  });

  it('reveals human-facing specs and keeps ids under Technical details', async () => {
    arrangeHistory();
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);

    await expandDeck();

    expect(screen.getByTestId('version-deck-toggle-rep-proxy')).toHaveAttribute(
      'aria-expanded',
      'true'
    );
    expect(screen.getByText('H.264')).toBeInTheDocument();
    expect(screen.queryByText('DETAIL.SHELL.FILES.CURRENT')).not.toBeInTheDocument();

    const technicalDetails = screen.getByText('DETAIL.SHELL.FILES.TECHNICAL_DETAILS');
    await userEvent.click(technicalDetails);
    expect(screen.getByText('DETAIL.SHELL.FILES.REPRESENTATION_ID')).toBeInTheDocument();
    expect(screen.getByText('rep-proxy')).toBeInTheDocument();
    expect(screen.getByText('s3://bucket/proxy.mp4')).toBeInTheDocument();
    expect(screen.queryByTestId('version-history-pill-rep-proxy')).not.toBeInTheDocument();
  });

  it('keeps the identity row to one line under every flag at once', () => {
    // The congestion case, which the size fix makes common: name + version +
    // size + three state flags used to share ONE flex-wrap row and wrapped at
    // whatever point the pill run happened to reach, so the size landed at a
    // different x on every deck. Identity and size now hold row 1; the textual
    // flags drop to row 2.
    arrangeHistory();
    render(
      <VersionDeck
        assetId="ast-1"
        rep={{
          ...rep,
          purposes: ['proxy/viewing', 'still/thumbnail', 'source/original'],
          sizeBytes: 211091778,
          // A lifecycle rule moved the file offline: the class says so, the status stays
          // `available` (one classification for every reader).
          components: [
            {
              componentId: 'comp-1',
              locations: [
                { locationId: 'loc-1', storageClass: 'GLACIER', storageStatus: 'available' },
              ],
            },
          ],
        }}
        inPlayer
      />
    );

    const toggle = screen.getByTestId('version-deck-toggle-rep-proxy');
    const [identityRow, stateRow] = Array.from(toggle.children);

    // Row 1: name, size — and nothing that can push the size around.
    expect(identityRow).toHaveTextContent('Viewing Proxy');
    // The version label is absent until the version list loads (no integer on the rep).
    expect(identityRow).not.toHaveTextContent('DETAIL.VERSION_DISPLAY');
    // The identity row shows three significant figures; the exact size is its tooltip.
    expect(identityRow).toHaveTextContent('201 MB');
    expect(screen.getByTitle('201.31 MB')).toBeInTheDocument();
    expect(identityRow).not.toHaveTextContent('DETAIL.SHELL.FILES.IN_PLAYER');

    // Row 2: every textual flag, together.
    expect(stateRow).toHaveTextContent('Thumbnail');
    expect(stateRow).toHaveTextContent('DETAIL.SHELL.FILES.ORIGINAL');
    expect(stateRow).toHaveTextContent('DETAIL.SHELL.FILES.TIER_OFFLINE');
    expect(stateRow).toHaveTextContent('DETAIL.SHELL.FILES.IN_PLAYER');
  });

  it('stays a single row when a deck has no state to report', () => {
    arrangeHistory();
    render(
      <VersionDeck
        assetId="ast-1"
        rep={{ ...rep, purposes: ['still/filmstrip'], originalSource: null }}
        inPlayer={false}
      />
    );

    // No empty second row as padding — most decks are plain.
    expect(screen.getByTestId('version-deck-toggle-rep-proxy').children).toHaveLength(1);
  });

  it('keeps the icon-only ⭑ on the identity row rather than opening a second one', () => {
    // A whole row for one 16px star was wasted height, and source_original is
    // the single most common deck to carry it.
    arrangeHistory();
    render(
      <VersionDeck
        assetId="ast-1"
        rep={{ ...rep, purposes: ['source/original'], originalSource: null }}
        inPlayer={false}
      />
    );

    const toggle = screen.getByTestId('version-deck-toggle-rep-proxy');
    expect(toggle.children).toHaveLength(1);
    expect(
      toggle.children[0]!.querySelector('[aria-label="DETAIL.SHELL.FILES.ORIGINAL"]')
    ).not.toBeNull();
  });

  it('marks the original without repeating the purpose already in the title', () => {
    arrangeHistory();
    render(
      <VersionDeck
        assetId="ast-1"
        rep={{ ...rep, purposes: ['proxy/viewing', 'source/original'], originalSource: null }}
        inPlayer={false}
      />
    );

    // The title carries the display purpose, so there is no lowercase chip
    // restating it — that duplication was on every deck ("Thumbnail" +
    // "thumbnail"). The ⭑ chip stays, with its text, because "this proxy is also
    // the original" is not something the title says.
    expect(screen.getByText('Viewing Proxy')).toBeInTheDocument();
    expect(screen.queryByText('viewing proxy')).toBeNull();
    expect(screen.getByText('DETAIL.SHELL.FILES.ORIGINAL')).toBeInTheDocument();
  });

  it('drops the ⭑ chip text when the title already names the original', () => {
    arrangeHistory();
    render(
      <VersionDeck
        assetId="ast-1"
        rep={{ ...rep, purposes: ['source/original'], originalSource: null }}
        inPlayer={false}
      />
    );

    expect(screen.getByText('Original')).toBeInTheDocument(); // deck name
    // Icon-only: the star still marks the original, but the words are not
    // printed twice side by side. The label survives for assistive tech.
    expect(screen.queryByText('DETAIL.SHELL.FILES.ORIGINAL')).toBeNull();
    expect(screen.getByLabelText('DETAIL.SHELL.FILES.ORIGINAL')).toBeInTheDocument();
  });

  it('still chips a purpose the title does NOT cover', () => {
    arrangeHistory();
    render(
      <VersionDeck
        assetId="ast-1"
        rep={{ ...rep, purposes: ['proxy/viewing', 'still/thumbnail'], originalSource: null }}
        inPlayer={false}
      />
    );

    // A multi-purpose rep is exactly what the chips are for: the title can only
    // show one purpose, so the second must be visible somewhere.
    expect(screen.getByText('Viewing Proxy')).toBeInTheDocument();
    expect(screen.getByText('Thumbnail')).toBeInTheDocument();
  });

  it('shows the current version label in the header once the list is loaded', async () => {
    arrangeHistory({
      currentVersionId: 'ver-3',
      versions: [ver(1), ver(2), ver(3, {}, true)],
    });
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);
    await expandDeck();
    expect(
      screen
        .getByTestId('version-deck-toggle-rep-proxy')
        .querySelector('[title="DETAIL.SHELL.FILES.CURRENT_VERSION"]')
    ).toHaveTextContent('v3');
  });

  it('shows the stored current version in the collapsed header without fetching the list', () => {
    arrangeHistory(undefined);
    render(
      <VersionDeck
        assetId="ast-1"
        rep={{ ...rep, versionSummary: { currentLabel: 'v3', versionCount: 3 } }}
        inPlayer={false}
      />
    );
    const toggle = screen.getByTestId('version-deck-toggle-rep-proxy');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    const pill = toggle.querySelector('[title="DETAIL.SHELL.FILES.CURRENT_VERSION"]');
    expect(pill).toHaveTextContent('v3');
    expect(pill).toHaveAttribute('aria-label', 'DETAIL.SHELL.FILES.CURRENT_VERSION v3');
    expect(screen.getByLabelText('DETAIL.SHELL.FILES.CURRENT_VERSION v3')).toBe(pill);
    expect(versionsMock).toHaveBeenCalled();
    expect(versionsMock.mock.calls.every(([, , enabled]) => enabled === false)).toBe(true);
  });

  it('shows no version pill on a collapsed card the server has no summary for', () => {
    arrangeHistory(undefined);
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);
    expect(
      screen
        .getByTestId('version-deck-toggle-rep-proxy')
        .querySelector('[title="DETAIL.SHELL.FILES.CURRENT_VERSION"]')
    ).toBeNull();
  });

  it('counts versions from the stored summary while the list is loading', async () => {
    arrangeHistory(undefined, true);
    render(
      <VersionDeck
        assetId="ast-1"
        rep={{ ...rep, versionSummary: { currentLabel: 'v3', versionCount: 3 } }}
        inPlayer={false}
      />
    );
    await expandDeck();
    expect(screen.getByText('DETAIL.SHELL.FILES.VERSION_COUNT 3')).toBeInTheDocument();
  });

  it('prefers the loaded version list over the stored summary', async () => {
    arrangeHistory({
      currentVersionId: 'ver-3',
      versions: [ver(1), ver(2), ver(3, {}, true)],
    });
    render(
      <VersionDeck
        assetId="ast-1"
        rep={{ ...rep, versionSummary: { currentLabel: 'v2', versionCount: 2 } }}
        inPlayer={false}
      />
    );
    await expandDeck();
    expect(
      screen
        .getByTestId('version-deck-toggle-rep-proxy')
        .querySelector('[title="DETAIL.SHELL.FILES.CURRENT_VERSION"]')
    ).toHaveTextContent('v3');
  });

  it('lists versions newest-first by orderKey, marks current, and restores by versionId', async () => {
    arrangeHistory({
      currentVersionId: 'ver-3',
      // Storage order ascending, as the API returns it.
      versions: [
        ver(1, { changelog: 'ingest' }),
        ver(2, { changelog: 're-encode', createdByRunId: 'run-b2f7aaaa' }),
        ver(3, { changelog: 'latest' }, true),
      ],
    });
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);

    await expandDeck();
    expect(versionsMock).toHaveBeenLastCalledWith('ast-1', 'rep-proxy', true);

    const rows = screen.getAllByTestId(/^version-row-/);
    expect(rows.map((r) => r.getAttribute('data-testid'))).toEqual([
      'version-row-ver-3',
      'version-row-ver-2',
      'version-row-ver-1',
    ]);
    expect(screen.getByTestId('version-current-ver-3')).toBeInTheDocument();
    expect(screen.queryByTestId('version-current-ver-2')).toBeNull();
    expect(screen.getByText(/b2f7aaaa/)).toBeInTheDocument();

    // The current row has no Restore button; the two older ones do.
    const restoreButtons = screen.getAllByRole('button', { name: /RESTORE/ });
    expect(restoreButtons).toHaveLength(2);
    await restoreAndConfirm(restoreButtons[0]);
    expect(restoreMutate).toHaveBeenCalledWith(
      { repId: 'rep-proxy', versionId: 'ver-2' },
      expect.anything()
    );
  });

  it('says the restore was requested rather than done, after a 202', async () => {
    arrangeHistory({ currentVersionId: 'ver-3', versions: [ver(2), ver(3, {}, true)] });
    restoreMutate.mockImplementation((_vars, opts) => opts.onSuccess({}));
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);
    await expandDeck();
    await restoreAndConfirm(screen.getByRole('button', { name: /RESTORE/ }));
    expect(toastSuccess).toHaveBeenCalledWith('DETAIL.SHELL.FILES.RESTORED_TOAST v2');
  });

  it('surfaces the connector message on a 422 and a plain notice on a 409', async () => {
    arrangeHistory({ currentVersionId: 'ver-3', versions: [ver(2), ver(3, {}, true)] });
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);
    await expandDeck();

    restoreMutate.mockImplementationOnce((_vars, opts) =>
      opts.onError(
        Object.assign(new Error('Connector is read-only'), {
          status: 422,
          code: 'CONNECTOR_READ_ONLY',
        })
      )
    );
    await restoreAndConfirm(screen.getByRole('button', { name: /RESTORE/ }));
    expect(toastError).toHaveBeenLastCalledWith('Connector is read-only');

    restoreMutate.mockImplementationOnce((_vars, opts) =>
      opts.onError(Object.assign(new Error('gone'), { status: 409 }))
    );
    await restoreAndConfirm(screen.getByRole('button', { name: /RESTORE/ }));
    expect(toastError).toHaveBeenLastCalledWith('DETAIL.SHELL.FILES.RESTORE_GONE');
  });

  it('explains a 403 as a permission problem and RESTORE_IN_PROGRESS as a wait', async () => {
    arrangeHistory({ currentVersionId: 'ver-3', versions: [ver(2), ver(3, {}, true)] });
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);
    await expandDeck();

    restoreMutate.mockImplementationOnce((_vars, opts) =>
      opts.onError(Object.assign(new Error('Forbidden'), { status: 403 }))
    );
    await restoreAndConfirm(screen.getByRole('button', { name: /RESTORE/ }));
    expect(toastError).toHaveBeenLastCalledWith('DETAIL.SHELL.FILES.RESTORE_FORBIDDEN');

    restoreMutate.mockImplementationOnce((_vars, opts) =>
      opts.onError(Object.assign(new Error('busy'), { status: 409, code: 'RESTORE_IN_PROGRESS' }))
    );
    await restoreAndConfirm(screen.getByRole('button', { name: /RESTORE/ }));
    expect(toastError).toHaveBeenLastCalledWith('DETAIL.SHELL.FILES.RESTORE_IN_PROGRESS');
  });

  it('offers no Restore for a version whose bytes are already current', async () => {
    arrangeHistory({
      currentVersionId: 'ver-3',
      versions: [
        ver(1, { contentHash: 'h-1' }),
        ver(2, { contentHash: 'h-2' }),
        ver(3, { contentHash: 'h-1', restoredFrom: 'ver-1' }, true),
      ],
    });
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);
    await expandDeck();
    expect(screen.queryByTestId('restore-version-ver-1')).toBeNull();
    expect(screen.getByTestId('restore-version-ver-2')).toBeInTheDocument();
  });

  it('explains RESTORE_ALREADY_CURRENT', async () => {
    arrangeHistory({ currentVersionId: 'ver-3', versions: [ver(2), ver(3, {}, true)] });
    restoreMutate.mockImplementationOnce((_vars, opts) =>
      opts.onError(
        Object.assign(new Error('same'), { status: 409, code: 'RESTORE_ALREADY_CURRENT' })
      )
    );
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);
    await expandDeck();
    await restoreAndConfirm(screen.getByRole('button', { name: /RESTORE/ }));
    expect(toastError).toHaveBeenLastCalledWith('DETAIL.SHELL.FILES.RESTORE_ALREADY_CURRENT');
  });

  it('offers no Restore to a user who may not update the asset', async () => {
    assetPermissions.canUpdate = false;
    arrangeHistory({ currentVersionId: 'ver-3', versions: [ver(1), ver(2), ver(3, {}, true)] });
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);
    await expandDeck();

    expect(screen.getAllByTestId(/^version-row-/)).toHaveLength(3);
    expect(screen.queryByRole('button', { name: /RESTORE/ })).toBeNull();
    // Reading stays: play, download and view are still offered.
    expect(screen.getByTestId('download-version-ver-1')).toBeInTheDocument();
  });

  it('asks before restoring, and Cancel sends nothing', async () => {
    arrangeHistory({ currentVersionId: 'ver-3', versions: [ver(2), ver(3, {}, true)] });
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);
    await expandDeck();

    await userEvent.click(screen.getByTestId('restore-version-ver-2'));
    expect(screen.getByTestId('restore-version-dialog')).toHaveTextContent(
      'DETAIL.SHELL.FILES.RESTORE_CONFIRM_TITLE v2'
    );
    // Every string in the dialog (it renders in a portal) resolves in a namespace.
    expect(document.body).not.toHaveTextContent('NO_NAMESPACE');
    expect(restoreMutate).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.CANCEL' }));
    expect(screen.queryByTestId('restore-version-dialog')).toBeNull();
    expect(restoreMutate).not.toHaveBeenCalled();
  });

  it('sends one request for a double press on Confirm', async () => {
    arrangeHistory({ currentVersionId: 'ver-3', versions: [ver(2), ver(3, {}, true)] });
    // The request never settles, as when the network is slow.
    restoreMutate.mockImplementation(() => undefined);
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);
    await expandDeck();

    await userEvent.click(screen.getByTestId('restore-version-ver-2'));
    const confirm = screen.getByTestId('restore-version-confirm');
    await userEvent.dblClick(confirm);
    // Reopening and confirming again while the first is in flight sends nothing.
    await userEvent.click(screen.getByTestId('restore-version-ver-2'));
    await userEvent.click(screen.getByTestId('restore-version-confirm'));
    expect(restoreMutate).toHaveBeenCalledTimes(1);
  });

  it('shows a restore in flight and disables every Restore until it finishes', async () => {
    arrangeHistory({
      currentVersionId: 'ver-3',
      versions: [ver(1), ver(2), ver(3, {}, true)],
      restoreRequest: {
        status: 'requested',
        versionId: 'ver-1',
        requestedAt: '2026-11-22T07:00:00Z',
      },
    });
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);
    await expandDeck();

    const status = screen.getByTestId('version-restore-status');
    expect(status).toHaveAttribute('data-status', 'requested');
    expect(status).toHaveTextContent('DETAIL.SHELL.FILES.RESTORE_STATUS_PENDING v1');
    for (const id of ['ver-1', 'ver-2']) {
      expect(screen.getByTestId(`restore-version-${id}`)).toBeDisabled();
    }
  });

  it('tells the user when a restore they watched fails, and keeps the failure visible', async () => {
    const versions = [ver(1), ver(2), ver(3, {}, true)];
    const requested = { versionId: 'ver-1', requestedAt: '2026-11-22T07:00:00Z' };
    arrangeHistory({
      currentVersionId: 'ver-3',
      versions,
      restoreRequest: { status: 'requested', ...requested },
    });
    const { rerender } = render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);
    await expandDeck();
    expect(toastError).not.toHaveBeenCalled();

    arrangeHistory({
      currentVersionId: 'ver-3',
      versions,
      restoreRequest: {
        status: 'failed',
        error: 'NoSuchVersion',
        failedAt: '2026-11-22T07:00:09Z',
        ...requested,
      },
    });
    // A new `rep` object: the deck is memoised, and a poll re-renders it through the
    // query, which the mocked hook cannot do on its own.
    rerender(<VersionDeck assetId="ast-1" rep={{ ...rep }} inPlayer={false} />);

    expect(toastError).toHaveBeenCalledWith('DETAIL.SHELL.FILES.RESTORE_COPY_FAILED v1');
    expect(screen.getByTestId('version-restore-status')).toHaveAttribute('data-status', 'failed');
    // Restore is offered again once the failed request no longer holds the slot.
    expect(screen.getByTestId('restore-version-ver-1')).toBeEnabled();
  });

  it('announces a watched restore completing with the version it became', async () => {
    const requested = { versionId: 'ver-1', requestedAt: '2026-11-22T07:00:00Z' };
    arrangeHistory({
      currentVersionId: 'ver-3',
      versions: [ver(1), ver(2), ver(3, {}, true)],
      restoreRequest: { status: 'requested', ...requested },
    });
    const { rerender } = render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);
    await expandDeck();

    arrangeHistory({
      currentVersionId: 'ver-4',
      versions: [ver(1), ver(2), ver(3), ver(4, { restoredFrom: 'ver-1' }, true)],
      restoreRequest: { status: 'completed', resultVersionId: 'ver-4', ...requested },
    });
    // A new `rep` object: the deck is memoised, and a poll re-renders it through the
    // query, which the mocked hook cannot do on its own.
    rerender(<VersionDeck assetId="ast-1" rep={{ ...rep }} inPlayer={false} />);

    expect(toastSuccess).toHaveBeenCalledWith('DETAIL.SHELL.FILES.RESTORE_COMPLETED_TOAST v1 v4');
    expect(screen.queryByTestId('version-restore-status')).toBeNull();
  });

  it('announces a restore it asked for even when the copy finished before a poll', async () => {
    const requested = { versionId: 'ver-1', requestedAt: '2026-11-22T07:00:00Z' };
    arrangeHistory({ currentVersionId: 'ver-3', versions: [ver(1), ver(2), ver(3, {}, true)] });
    restoreMutate.mockImplementation((_vars, opts) => opts.onSuccess(requested));
    const { rerender } = render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);
    await expandDeck();
    await restoreAndConfirm(screen.getByTestId('restore-version-ver-1'));

    // The next listing already reads completed: no poll ever saw it `requested`.
    arrangeHistory({
      currentVersionId: 'ver-4',
      versions: [ver(1), ver(2), ver(3), ver(4, { restoredFrom: 'ver-1' }, true)],
      restoreRequest: { status: 'completed', resultVersionId: 'ver-4', ...requested },
    });
    rerender(<VersionDeck assetId="ast-1" rep={{ ...rep }} inPlayer={false} />);

    expect(toastSuccess).toHaveBeenCalledWith('DETAIL.SHELL.FILES.RESTORE_COMPLETED_TOAST v1 v4');
  });

  it('names the version as the user saw it when retention shifts the labels', async () => {
    const requested = { versionId: 'ver-8', requestedAt: '2026-11-22T07:00:00Z' };
    const row = (n: number, label: string, extra = {}, current = false) => ({
      ...ver(n, extra, current),
      label,
    });
    arrangeHistory({
      currentVersionId: 'ver-9',
      versions: [row(1, 'v1'), row(8, 'v2'), row(9, 'v3', {}, true)],
    });
    restoreMutate.mockImplementation((_vars, opts) => opts.onSuccess(requested));
    const { rerender } = render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);
    await expandDeck();
    await restoreAndConfirm(screen.getByTestId('restore-version-ver-8'));

    // The copy registered and retention pruned ver-1: ver-8 is now "v1".
    arrangeHistory({
      currentVersionId: 'ver-10',
      versions: [row(8, 'v1'), row(9, 'v2'), row(10, 'v3', { restoredFrom: 'ver-8' }, true)],
      restoreRequest: { status: 'completed', resultVersionId: 'ver-10', ...requested },
    });
    rerender(<VersionDeck assetId="ast-1" rep={{ ...rep }} inPlayer={false} />);

    expect(toastSuccess).toHaveBeenCalledWith('DETAIL.SHELL.FILES.RESTORE_COMPLETED_TOAST v2 v3');
  });

  it('does not toast an old failure the page never saw in flight', async () => {
    arrangeHistory({
      currentVersionId: 'ver-3',
      versions: [ver(1), ver(3, {}, true)],
      restoreRequest: {
        status: 'failed',
        versionId: 'ver-1',
        requestedAt: '2026-11-21T07:00:00Z',
        failedAt: '2026-11-21T07:00:09Z',
      },
    });
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);
    await expandDeck();
    expect(toastError).not.toHaveBeenCalled();
    expect(screen.getByTestId('version-restore-status')).toHaveAttribute('data-status', 'failed');
  });

  it('shows Imported, Recorded late and Restored from <label> pills', async () => {
    arrangeHistory({
      currentVersionId: 'ver-3',
      versions: [
        ver(1, { imported: true }),
        ver(2, { late: true }),
        ver(3, { restoredFrom: 'ver-1' }, true),
      ],
    });
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);
    await expandDeck();
    expect(screen.getByText('DETAIL.SHELL.FILES.IMPORTED')).toBeInTheDocument();
    // The note of a late or imported row is translated from its flag, not the English
    // text the backend stored with it.
    expect(screen.getByTestId('version-row-ver-1')).toHaveTextContent(
      'DETAIL.SHELL.FILES.IMPORTED_CHANGELOG'
    );
    expect(screen.getByTestId('version-row-ver-2')).toHaveTextContent(
      'DETAIL.SHELL.FILES.LATE_CHANGELOG'
    );
    expect(screen.getByTestId('version-late-ver-2')).toHaveTextContent('DETAIL.SHELL.FILES.LATE');
    expect(screen.getByTestId('version-restored-from-ver-3')).toHaveTextContent(
      'DETAIL.SHELL.FILES.RESTORED_FROM v1'
    );
  });

  it('marks a viewed historical version as a read-only snapshot (no player swap)', async () => {
    arrangeHistory({
      currentVersionId: 'ver-3',
      versions: [ver(1, { changelog: 'ingest', technical: { codec: 'ProRes' } }), ver(3, {}, true)],
    });
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);

    await expandDeck();
    await userEvent.click(screen.getAllByRole('button', { name: /VIEW/ })[1]);

    expect(screen.getByText(/SNAPSHOT_CHIP v1/)).toBeInTheDocument();
    expect(screen.getByText('ProRes')).toBeInTheDocument();
  });

  it('plays and downloads a retained version by its versionId (asset versions)', async () => {
    arrangeHistory({
      currentVersionId: 'ver-3',
      versions: [ver(2, { changelog: 'overwrite', objectVersionId: 's3-v2' })],
    });
    function Probe() {
      const selection = usePlaybackSelection('ast-1');
      const { selectPlaybackFile } = useAssetDetailActions();
      return (
        <>
          <span data-testid="version-probe">{selection ? JSON.stringify(selection) : 'none'}</span>
          <button
            type="button"
            data-testid="version-probe-reset"
            onClick={() => selectPlaybackFile(null)}
          >
            reset
          </button>
        </>
      );
    }
    render(
      <>
        <Probe />
        <VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />
      </>
    );
    await expandDeck();

    expect(screen.getByText('v2')).toHaveAttribute(
      'title',
      'DETAIL.SHELL.FILES.S3_VERSION_TITLE s3-v2'
    );
    await userEvent.click(screen.getByTestId('download-version-ver-2'));
    expect(downloadMock).toHaveBeenCalledWith([
      { assetId: 'ast-1', representationId: 'rep-proxy', versionId: 'ver-2' },
    ]);

    await userEvent.click(screen.getByTestId('play-version-ver-2'));
    const selection = JSON.parse(screen.getByTestId('version-probe').textContent ?? '{}');
    expect(selection).toMatchObject({
      representationId: 'rep-proxy',
      versionId: 'ver-2',
      purpose: 'proxy/viewing',
    });
    await userEvent.click(screen.getByTestId('version-probe-reset'));
  });

  it('says why a version whose bytes are gone cannot be played or restored', async () => {
    arrangeHistory({
      currentVersionId: 'ver-2',
      versions: [
        ver(1, { restorable: false, removedAt: '2026-11-01T00:00:00Z' }),
        ver(2, {}, true),
      ],
    });
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);
    await expandDeck();

    expect(screen.getByTestId('version-unavailable-ver-1')).toHaveAttribute(
      'title',
      'DETAIL.SHELL.FILES.VERSION_REMOVED_TITLE'
    );
    expect(screen.queryByTestId('play-version-ver-1')).toBeNull();
    expect(screen.queryByTestId('download-version-ver-1')).toBeNull();
    expect(screen.queryByRole('button', { name: /RESTORE/ })).toBeNull();
    expect(screen.getAllByRole('button', { name: /VIEW/ })).toHaveLength(2);
  });

  it('lists the renditions each version produced', async () => {
    arrangeHistory({
      currentVersionId: 'ver-2',
      versions: [
        ver(1, { derivatives: [{ representationId: 'rep-p', purposes: ['proxy/viewing'] }] }),
        ver(2, {}, true),
      ],
    });
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);
    await expandDeck();
    const produced = screen.getByTestId('version-derivatives-ver-1');
    expect(produced.textContent).toBe('DETAIL.SHELL.FILES.PRODUCED 1');
    expect(produced.getAttribute('title')).toContain('DETAIL.SHELL.FILES.PRODUCED_ITEM');
    expect(produced.getAttribute('title')).not.toContain('\\n');
  });

  it('shows when the current bytes were last seen again', async () => {
    arrangeHistory({
      currentVersionId: 'ver-1',
      currentDetail: { versionId: 'ver-1', label: 'v1', lastSeenAt: '2026-11-16T10:00:00Z' },
      versions: [],
    });
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);
    await expandDeck();
    // Formatted for the reader, never the raw ISO string.
    expect(screen.getByTestId('version-last-seen')).toHaveTextContent(
      formatDateTime('2026-11-16T10:00:00Z')
    );
    expect(screen.getByTestId('version-last-seen')).not.toHaveTextContent('2026-11-16T10:00:00Z');
  });

  it('shows a Clip pill on a rendition cut from a segment, and none on a whole-asset one', () => {
    arrangeHistory();
    const clipped: AssetRepresentation = {
      ...rep,
      representationId: 'rep-clip',
      purposes: ['proxy/reframe'],
      technical: { reframe: { aspectRatio: '9x16', clip: { startMs: '6000', endMs: '7500' } } },
    };
    const whole: AssetRepresentation = {
      ...rep,
      representationId: 'rep-whole',
      purposes: ['proxy/reframe'],
      technical: { reframe: { aspectRatio: '9x16' } },
    };
    render(
      <>
        <VersionDeck assetId="ast-1" rep={clipped} inPlayer={false} />
        <VersionDeck assetId="ast-1" rep={whole} inPlayer={false} />
      </>
    );
    expect(screen.getByTestId('deck-clip-rep-clip')).toHaveTextContent(
      'DETAIL.SHELL.FILES.CLIP_WINDOW 00:06–00:07'
    );
    expect(screen.queryByTestId('deck-clip-rep-whole')).not.toBeInTheDocument();
    // Both titles read the same; the pill is what tells them apart.
    expect(screen.getAllByText('Reframed Copy · 9:16')).toHaveLength(2);
  });

  it('renders the Files expander with locations and format tags', async () => {
    arrangeHistory();
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);

    // Expanding the deck expands the component list too — no second click.
    await expandDeck();
    expect(screen.getByText('S3')).toBeInTheDocument();
    expect(screen.getByText('DETAIL.SHELL.FILES.PRIMARY')).toBeInTheDocument();
    expect(screen.getByText('mp4')).toBeInTheDocument();
    await openTechnicalDetails();
    expect(screen.getByText('s3://bucket/proxy.mp4')).toBeInTheDocument();
  });

  it('caps a long component list and lets the tail be opened and closed', async () => {
    // Opening a deck now opens its component list, and a package rep carries a
    // dozen components with two locations each — uncapped that made the card
    // ~1.9x the panel viewport, burying every other file below it.
    arrangeHistory();
    render(
      <VersionDeck
        assetId="ast-1"
        rep={{
          ...rep,
          components: Array.from({ length: 12 }, (_, i) => ({
            componentId: `comp-${i}`,
            kind: 'video',
            format: 'mxf',
            locations: [{ locationId: `loc-${i}`, provider: 's3', uri: `s3://b/track_${i}.mxf` }],
          })),
        }}
        inPlayer={false}
      />
    );
    await expandDeck();

    expect(screen.getAllByTestId(/^component-row-/)).toHaveLength(4);
    const pill = screen.getByTestId('more-components-pill');
    expect(pill).toHaveTextContent('DETAIL.SHELL.FILES.MORE_FILES_PILL 8');

    await userEvent.click(pill);
    expect(screen.getAllByTestId(/^component-row-/)).toHaveLength(12);
    // The pill must survive being used — keyed off the hidden count it unmounted
    // on first click, leaving no way back to the short list.
    expect(screen.getByTestId('more-components-pill')).toHaveTextContent(
      'DETAIL.SHELL.FILES.FEWER_FILES_PILL'
    );

    await userEvent.click(screen.getByTestId('more-components-pill'));
    expect(screen.getAllByTestId(/^component-row-/)).toHaveLength(4);
  });

  it('does not cap a list that fits', async () => {
    arrangeHistory();
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} />);
    await expandDeck();

    expect(screen.queryByTestId('more-components-pill')).toBeNull();
  });

  it('yields the cap to a deep link naming a component in the hidden tail', async () => {
    // Otherwise the link would point at a row that is not rendered.
    arrangeHistory();
    render(
      <VersionDeck
        assetId="ast-1"
        rep={{
          ...rep,
          components: Array.from({ length: 12 }, (_, i) => ({
            componentId: `comp-${i}`,
            kind: 'video',
            format: 'mxf',
            locations: [{ locationId: `loc-${i}`, provider: 's3', uri: `s3://b/track_${i}.mxf` }],
          })),
        }}
        inPlayer={false}
        focus={{ representationId: 'rep-proxy', componentId: 'comp-9' }}
      />
    );

    expect(screen.getByTestId('component-row-comp-9')).toBeInTheDocument();
    expect(screen.getAllByTestId(/^component-row-/)).toHaveLength(12);
  });

  it('names each copy button by its file so 24 of them are distinguishable', async () => {
    arrangeHistory();
    render(
      <VersionDeck
        assetId="ast-1"
        rep={{
          ...rep,
          components: [
            {
              componentId: 'comp-a',
              kind: 'video',
              format: 'mxf',
              locations: [
                { locationId: 'l1', provider: 's3', uri: 's3://b/pre/track_01_essence.mxf' },
                { locationId: 'l2', provider: 's3', uri: 's3://b/pre/track_02_essence.mxf' },
              ],
            },
          ],
        }}
        inPlayer={false}
      />
    );
    await expandDeck();
    await openTechnicalDetails();

    // This file mocks @/i18n to echo keys, so the name is the key plus the
    // filename. "Copy" repeated 24x gives a screen-reader user nothing to
    // choose between; the filename is what distinguishes them.
    expect(
      screen.getByRole('button', { name: 'common:ACTIONS.COPY track_01_essence.mxf' })
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'common:ACTIONS.COPY track_02_essence.mxf' })
    ).toBeInTheDocument();
  });

  it('shows the location key in full, with a copy button', async () => {
    // A derived key is ~130 chars in a ~320px rail, so the old single truncated
    // line hid the representation folder and filename — the parts that identify
    // the object — behind a hover tooltip.
    const longUri =
      's3://ex2-dev-derived-1234567-us-east-1/tenant/default/assets/' +
      '01a012b40e67_75721d9e1685/representations/rep-6c4f357b/v1/proxy.mp4';
    arrangeHistory();
    render(
      <VersionDeck
        assetId="ast-1"
        rep={{
          ...rep,
          components: [
            {
              componentId: 'comp-1',
              kind: 'video',
              format: 'mp4',
              locations: [{ locationId: 'loc-1', provider: 's3', uri: longUri }],
            },
          ],
        }}
        inPlayer={false}
      />
    );
    await expandDeck();
    await openTechnicalDetails();

    const path = screen.getByText(longUri);
    // Wrapped, not truncated: `break-all` is the only thing that wraps a key
    // with no spaces in it, and no `title` is needed when it is all visible.
    expect(path.className).toContain('break-all');
    expect(path.className).not.toContain('truncate');
    expect(path).not.toHaveAttribute('title');
    expect(screen.getByTestId('copy-location-uri')).toBeInTheDocument();
  });
});

describe('VersionDeck deep-link focus', () => {
  it('rings the targeted deck so the recipient can tell WHICH one was meant', () => {
    arrangeHistory();
    render(
      <VersionDeck
        assetId="ast-1"
        rep={rep}
        inPlayer={false}
        focus={{ representationId: 'rep-proxy' }}
      />
    );

    expect(screen.getByTestId('version-deck-rep-proxy')).toHaveAttribute('data-focused', 'true');
  });

  it('opens the file list and marks the targeted component without a click', () => {
    arrangeHistory();
    render(
      <VersionDeck
        assetId="ast-1"
        rep={rep}
        inPlayer={false}
        focus={{ representationId: 'rep-proxy', componentId: 'comp-1' }}
      />
    );

    // Derived open state — a deep link arrives as a prop, so seeding useState
    // would never react to it.
    const row = screen.getByTestId('component-row-comp-1');
    expect(row).toHaveAttribute('aria-current', 'true');
    // Focusable so keyboard/AT users land on the target, not the top of the rail.
    expect(row).toHaveAttribute('tabindex', '-1');
    expect(screen.getByText('s3://bucket/proxy.mp4')).toBeInTheDocument();
  });

  it('leaves untargeted component rows out of the tab order', () => {
    arrangeHistory();
    render(
      <VersionDeck
        assetId="ast-1"
        rep={rep}
        inPlayer={false}
        focus={{ representationId: 'rep-proxy', componentId: 'other-comp' }}
      />
    );

    const row = screen.getByTestId('component-row-comp-1');
    expect(row).not.toHaveAttribute('aria-current');
    expect(row).not.toHaveAttribute('tabindex');
  });

  it('opens the history fan and inspects the targeted version', () => {
    arrangeHistory({
      currentVersionId: 'ver-3',
      versions: [ver(1, { changelog: 'ingest', technical: { codec: 'ProRes' } }), ver(3, {}, true)],
    });
    render(
      <VersionDeck
        assetId="ast-1"
        rep={rep}
        inPlayer={false}
        focus={{ representationId: 'rep-proxy', version: 'ver-1' }}
      />
    );

    // A version target must also enable the lazy versions query, or the fan it
    // opens would have nothing to show.
    expect(versionsMock).toHaveBeenLastCalledWith('ast-1', 'rep-proxy', true);
    expect(screen.getByText(/SNAPSHOT_CHIP v1/)).toBeInTheDocument();
  });

  it('renders normally when no deep link targets this deck', () => {
    arrangeHistory();
    render(<VersionDeck assetId="ast-1" rep={rep} inPlayer={false} focus={null} />);

    expect(screen.getByTestId('version-deck-rep-proxy')).not.toHaveAttribute('data-focused');
    // Files list stays collapsed — a stale or absent link must not expand things.
    expect(screen.queryByText('s3://bucket/proxy.mp4')).not.toBeInTheDocument();
  });

  it('lets the reader collapse a deep-linked deck again', async () => {
    arrangeHistory();
    render(
      <VersionDeck
        assetId="ast-1"
        rep={rep}
        inPlayer={false}
        focus={{ representationId: 'rep-proxy' }}
      />
    );

    // `focus` stays set for the life of the page. Deriving the open state from it
    // pinned the deck open: the click flipped internal state with no visible
    // effect and `aria-expanded` was stuck reporting true.
    const toggle = screen.getByTestId('version-deck-toggle-rep-proxy');
    expect(toggle).toHaveAttribute('aria-expanded', 'true');

    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('H.264')).not.toBeInTheDocument();
    // No dangling IDREF once the body it names is gone.
    expect(toggle).not.toHaveAttribute('aria-controls');
  });

  it('does not re-grab focus when the same target is reopened by hand', async () => {
    arrangeHistory();
    render(
      <VersionDeck
        assetId="ast-1"
        rep={rep}
        inPlayer={false}
        focus={{ representationId: 'rep-proxy', componentId: 'comp-1' }}
      />
    );

    const toggle = screen.getByTestId('version-deck-toggle-rep-proxy');
    await userEvent.click(toggle); // collapse
    await userEvent.click(toggle); // reopen

    // The jump belongs to the link, not to every open. Reopening by hand should
    // leave focus on the control the reader just pressed.
    expect(document.activeElement).toBe(toggle);
  });
});

/**
 * Loading a specific file into the player.
 *
 * The player otherwise resolves the asset's viewing_proxy — one representation, chosen by
 * purpose — which can never reach a separated stem. Purpose is not even unique: the test
 * asset carries sixteen `stem_vocals` representations, so a purpose-based request names a
 * set rather than a file. These decks therefore hand the player an exact location.
 */
describe('loading a file into the player', () => {
  /** Exposes the store's selection and a reset, since the store is a module singleton. */
  function Probe() {
    const selection = usePlaybackSelection('asset-1');
    const { selectPlaybackFile } = useAssetDetailActions();
    return (
      <div>
        <span data-testid="probe-selection">{selection ? JSON.stringify(selection) : 'none'}</span>
        <button type="button" data-testid="probe-reset" onClick={() => selectPlaybackFile(null)}>
          reset
        </button>
      </div>
    );
  }

  const managedRep: AssetRepresentation = {
    representationId: 'rep-a08230a1',
    purposes: ['stem_vocals'],
    sizeBytes: 21_169_928,
    currentVersionId: 'ver-2',
    technical: { sample_rate: 44_100 },
    effectiveStorageStatus: 'available',
    originalSource: null,
    components: [
      {
        componentId: 'comp-vocals',
        kind: 'audio',
        format: 'wav',
        locations: [
          {
            locationId: 'loc-vocals',
            provider: 's3',
            origin: 'managed',
            uri: 's3://derived/tenant/default/assets/asset-1/representations/rep-a08230a1/sha256-95e198c52d588fe0/vocals.wav',
            storageClass: 'STANDARD',
            storageStatus: 'available',
          },
        ],
      },
    ],
  };

  function renderDeck(rep: AssetRepresentation = managedRep) {
    arrangeHistory();
    return render(
      <>
        <Probe />
        <VersionDeck assetId="asset-1" rep={rep} inPlayer={false} />
      </>
    );
  }

  async function reset() {
    await userEvent.click(screen.getByTestId('probe-reset'));
  }

  it('offers a play control on a managed location', async () => {
    renderDeck();
    await expandDeck('rep-a08230a1');

    expect(screen.getByTestId('play-component-comp-vocals')).toBeInTheDocument();
    await reset();
  });

  it('hands the player the exact location, format and label', async () => {
    // The URI and format are what make it playable and pick the viewer; the asset is an MP4
    // whose stems are WAVs, so a viewer chosen from the asset type would be the video player.
    renderDeck();
    await expandDeck('rep-a08230a1');

    await userEvent.click(screen.getByTestId('play-component-comp-vocals'));
    const selection = JSON.parse(screen.getByTestId('probe-selection').textContent as string);

    expect(selection).toMatchObject({
      assetId: 'asset-1',
      representationId: 'rep-a08230a1',
      componentId: 'comp-vocals',
      format: 'wav',
    });
    expect(selection.uri).toContain('sha256-95e198c52d588fe0/vocals.wav');
    await reset();
  });

  it('the same control stops playback, so the reader is not stuck on one file', async () => {
    renderDeck();
    await expandDeck('rep-a08230a1');
    const play = screen.getByTestId('play-component-comp-vocals');

    await userEvent.click(play);
    expect(screen.getByTestId('probe-selection').textContent).not.toBe('none');
    await userEvent.click(screen.getByTestId('play-component-comp-vocals'));

    expect(screen.getByTestId('probe-selection').textContent).toBe('none');
  });

  it('reports which file is playing', async () => {
    renderDeck();
    await expandDeck('rep-a08230a1');

    await userEvent.click(screen.getByTestId('play-component-comp-vocals'));

    expect(screen.getByTestId('play-component-comp-vocals')).toHaveAttribute(
      'aria-pressed',
      'true'
    );
    await reset();
  });

  it('offers nothing for connector bytes', async () => {
    // A connector location lives in a bucket the media distribution does not serve, so a
    // play control there would hand the reader a 403.
    renderDeck({
      ...managedRep,
      components: [
        {
          ...managedRep.components![0],
          locations: [{ ...managedRep.components![0].locations[0], origin: 'connector' }],
        },
      ],
    });
    await expandDeck('rep-a08230a1');

    expect(screen.queryByTestId('play-component-comp-vocals')).not.toBeInTheDocument();
  });

  it('offers nothing for archived bytes', async () => {
    // Archived bytes need a restore before they can be fetched at all.
    renderDeck({
      ...managedRep,
      components: [
        {
          ...managedRep.components![0],
          locations: [{ ...managedRep.components![0].locations[0], storageStatus: 'archived' }],
        },
      ],
    });
    await expandDeck('rep-a08230a1');

    expect(screen.queryByTestId('play-component-comp-vocals')).not.toBeInTheDocument();
  });

  it('offers nothing when the location is not an s3 uri', async () => {
    renderDeck({
      ...managedRep,
      components: [
        {
          ...managedRep.components![0],
          locations: [{ ...managedRep.components![0].locations[0], uri: 'https://example/x.wav' }],
        },
      ],
    });
    await expandDeck('rep-a08230a1');

    expect(screen.queryByTestId('play-component-comp-vocals')).not.toBeInTheDocument();
  });

  it('a selection made on another asset does not leak into this one', async () => {
    // Navigating between assets must not leave the player pointed at the previous asset's
    // bytes; the selector compares rather than trusting a cleanup ran.
    function OtherProbe() {
      const selection = usePlaybackSelection('asset-2');
      return <span data-testid="other-selection">{selection ? 'leaked' : 'none'}</span>;
    }
    arrangeHistory();
    render(
      <>
        <Probe />
        <OtherProbe />
        <VersionDeck assetId="asset-1" rep={managedRep} inPlayer={false} />
      </>
    );
    await expandDeck('rep-a08230a1');

    await userEvent.click(screen.getByTestId('play-component-comp-vocals'));

    expect(screen.getByTestId('probe-selection').textContent).not.toBe('none');
    expect(screen.getByTestId('other-selection').textContent).toBe('none');
    await reset();
  });
});

describe('which deck claims the player', () => {
  it('a file loaded from the panel wins over the resolved viewing proxy', () => {
    // The regression this pins: reading the resolve alone left the pill on the Viewing Proxy
    // deck while a separated stem was playing. A pill that points confidently at the wrong
    // deck is worse than no pill, because a reader trusts it and reads the wrong metadata.
    expect(inPlayerRepresentationId('rep-a08230a1', 'rep-c562cb65')).toBe('rep-a08230a1');
  });

  it('falls back to the resolved proxy when nothing is loaded', () => {
    expect(inPlayerRepresentationId(null, 'rep-c562cb65')).toBe('rep-c562cb65');
    expect(inPlayerRepresentationId(undefined, 'rep-c562cb65')).toBe('rep-c562cb65');
  });

  it('claims no deck when neither is known', () => {
    // Before the resolve lands there is nothing in the player yet, so no deck should assert
    // that it is the source.
    expect(inPlayerRepresentationId(null, null)).toBeNull();
    expect(inPlayerRepresentationId(undefined, undefined)).toBeNull();
  });

  it('treats an empty id as absent rather than as a representation', () => {
    // The resolve reports '' when it resolved nothing playable; matching a deck against ''
    // would be matching against a representation id that cannot exist.
    expect(inPlayerRepresentationId('', 'rep-c562cb65')).toBe('rep-c562cb65');
    expect(inPlayerRepresentationId('', '')).toBeNull();
  });
});

describe('VersionDeck stem title', () => {
  const stemRep = (id: string, stem: string): AssetRepresentation => ({
    ...rep,
    representationId: id,
    purposes: ['stem/audio'],
    technical: { mediaType: 'audio', stem, sampleRate: '44100', separationTarget: stem },
  });

  it('names each stem in its always-visible header and accessible name', () => {
    arrangeHistory();
    render(
      <>
        <VersionDeck assetId="ast-1" rep={stemRep('rep-a', 'dialogue')} inPlayer={false} />
        <VersionDeck assetId="ast-1" rep={stemRep('rep-b', 'effects')} inPlayer={false} />
      </>
    );
    const purpose = humanizePurpose('stem/audio');
    expect(screen.getByText(`${purpose} · dialogue`)).toBeInTheDocument();
    expect(screen.getByText(`${purpose} · effects`)).toBeInTheDocument();
    expect(screen.getByTestId('version-deck-rep-a')).toHaveAttribute(
      'aria-label',
      `${purpose} · dialogue`
    );
  });

  it('does not repeat the stem name in the spec grid', async () => {
    arrangeHistory();
    render(<VersionDeck assetId="ast-1" rep={stemRep('rep-a', 'dialogue')} inPlayer={false} />);
    await expandDeck('rep-a');
    // The other technical fields still show; only the title's stem is left out.
    expect(screen.getByText('Media Type')).toBeInTheDocument();
    expect(screen.queryByText('Stem')).not.toBeInTheDocument();
  });
});

describe('VersionDeck downloads', () => {
  it('downloads exactly this representation and version without toggling the deck', async () => {
    arrangeHistory();
    render(<VersionDeck assetId="a1" rep={rep} inPlayer={false} />);
    await userEvent.click(screen.getByTestId('deck-download-rep-proxy'));
    expect(downloadMock).toHaveBeenCalledWith([
      { assetId: 'a1', representationId: 'rep-proxy', versionId: 'ver-3', componentId: undefined },
    ]);
    expect(screen.getByTestId('version-deck-toggle-rep-proxy')).toHaveAttribute(
      'aria-expanded',
      'false'
    );
  });

  it('is greyed out, not hidden, without the download permission', () => {
    arrangeHistory();
    downloadPermissions.canDownload = false;
    render(<VersionDeck assetId="a1" rep={rep} inPlayer={false} />);
    const button = screen.getByTestId('deck-download-rep-proxy');
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute('title', 'DOWNLOADS.NO_PERMISSION');
  });

  it('shows the storage tier of archived bytes', () => {
    arrangeHistory();
    const archivedRep: AssetRepresentation = {
      ...rep,
      components: [
        {
          ...rep.components![0],
          locations: [{ ...rep.components![0].locations[0], storageClass: 'DEEP_ARCHIVE' }],
        },
      ],
    };
    render(<VersionDeck assetId="a1" rep={archivedRep} inPlayer={false} />);
    expect(screen.getByTestId('deck-tier-rep-proxy')).toHaveTextContent(
      'DETAIL.SHELL.FILES.TIER_OFFLINE'
    );
  });

  it('offers a per-file download on a multi-file representation', async () => {
    arrangeHistory();
    const pkg: AssetRepresentation = {
      ...rep,
      components: [
        rep.components![0],
        {
          ...rep.components![0],
          componentId: 'comp-2',
          locations: [{ ...rep.components![0].locations[0], locationId: 'loc-2' }],
        },
      ],
    };
    render(<VersionDeck assetId="a1" rep={pkg} inPlayer={false} />);
    await expandDeck();
    // Expanding the deck already opens its file list.
    await userEvent.click(screen.getByTestId('download-component-comp-2'));
    expect(downloadMock).toHaveBeenLastCalledWith([
      { assetId: 'a1', representationId: 'rep-proxy', versionId: 'ver-3', componentId: 'comp-2' },
    ]);
  });
});

describe('VersionDeck upload in progress', () => {
  // Registered from the first part of a multipart upload (S3 GetPart): no size yet,
  // and the bytes are incomplete until the upload completes.
  const receivingRep: AssetRepresentation = {
    ...rep,
    representationId: 'rep-src',
    purposes: ['source/original'],
    sizeBytes: null,
    effectiveStorageStatus: 'receiving',
    components: [
      {
        componentId: 'comp-src',
        kind: 'video',
        format: 'mp4',
        locations: [
          {
            locationId: 'loc-src',
            provider: 's3',
            uri: 's3://bucket/incoming/clip.mp4',
            storageClass: 'STANDARD',
            storageStatus: 'receiving',
          },
        ],
      },
    ],
  };

  it('flags the representation as uploading and says its size is pending', () => {
    arrangeHistory();
    render(<VersionDeck assetId="ast-1" rep={receivingRep} inPlayer={false} />);
    const pill = screen.getByTestId('deck-receiving');
    expect(pill).toHaveTextContent('DETAIL.SHELL.FILES.RECEIVING');
    expect(pill).toHaveAttribute('title', 'DETAIL.SHELL.FILES.RECEIVING_HINT');
    expect(screen.getByText('DETAIL.SHELL.FILES.SIZE_PENDING')).toBeInTheDocument();
  });

  it('flags it from the file location when the representation rollup is empty', () => {
    // What the asset read returns live: the representation's rollup is null while its
    // only location is `receiving`.
    arrangeHistory();
    render(
      <VersionDeck
        assetId="ast-1"
        rep={{ ...receivingRep, effectiveStorageStatus: null }}
        inPlayer={false}
      />
    );
    expect(screen.getByTestId('deck-receiving')).toBeInTheDocument();
    expect(screen.getByText('DETAIL.SHELL.FILES.SIZE_PENDING')).toBeInTheDocument();
  });

  it('marks the receiving file location', async () => {
    arrangeHistory();
    render(<VersionDeck assetId="ast-1" rep={receivingRep} inPlayer={false} />);
    await expandDeck('rep-src');
    expect(screen.getByTestId('location-receiving-loc-src')).toHaveTextContent(
      'DETAIL.SHELL.FILES.RECEIVING_HINT'
    );
  });

  it('shows neither once the upload has completed', async () => {
    arrangeHistory();
    const done: AssetRepresentation = {
      ...receivingRep,
      sizeBytes: 15_511_331,
      effectiveStorageStatus: 'available',
      components: [
        {
          ...receivingRep.components![0],
          locations: [{ ...receivingRep.components![0].locations[0], storageStatus: 'available' }],
        },
      ],
    };
    render(<VersionDeck assetId="ast-1" rep={done} inPlayer={false} />);
    await expandDeck('rep-src');
    expect(screen.queryByTestId('deck-receiving')).not.toBeInTheDocument();
    expect(screen.queryByTestId('location-receiving-loc-src')).not.toBeInTheDocument();
    expect(screen.queryByText('DETAIL.SHELL.FILES.SIZE_PENDING')).not.toBeInTheDocument();
  });
});
