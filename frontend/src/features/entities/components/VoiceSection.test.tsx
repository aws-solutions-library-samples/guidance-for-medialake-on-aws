/**
 * Tests for VoiceSection — a person's stored voiceprints.
 *
 * * **Only while voiceprints persist.** With the tenant switch effectively anything but
 *   `persistent`, nothing is kept, so the section does not render.
 * * **Count and source hours** come from the person's active voice bindings only.
 * * **"Remove voice data"** asks first, needs the edit permission, and calls the
 *   detach route; it is offered for bound voice clusters too.
 * * **Voice clusters** bound to the person are listed with the hours they
 *   were heard in; each hour counts its turns from the speaker-turns lane and links to the
 *   first turn with the span to the last one.
 * * **Empty** only when both reads answered with nothing.
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockUseEntityEvidence = vi.fn();
const mockUseVoiceprintSettings = vi.fn();
const mockMutate = vi.fn();
const mockCan = vi.fn();
const mockConfirm = vi.fn();
const mockUsePersonVoices = vi.fn();
const mockUnbind = vi.fn();
const mockHasScope = vi.fn();
const mockLaneRows = vi.fn();

vi.mock('../api', () => ({
  useEntityEvidence: () => mockUseEntityEvidence(),
  useVoiceprintSettings: () => mockUseVoiceprintSettings(),
  useRemoveVoiceEvidence: () => ({ mutate: mockMutate, isPending: false }),
  usePersonVoices: () => mockUsePersonVoices(),
  useUnbindVoice: () => ({ mutate: mockUnbind, isPending: false }),
  // The person's asset links name the recordings they speak in (VoD interviews); none
  // here, so the section shows only the bindings and clusters each test sets up.
  useEntityRelationships: () => ({ data: [], isLoading: false, isSuccess: true }),
}));

vi.mock('@/authorization', () => ({
  usePermission: () => ({ can: mockCan, hasScope: mockHasScope }),
}));

vi.mock('@/features/asset-detail/api/queries', () => ({
  useAsset: (assetId: string) => ({ data: assetId ? { name: `Hour ${assetId}` } : undefined }),
}));

vi.mock('@/features/asset-detail/api/segments', () => ({
  useNamespaceSegments: (assetId: string) => ({
    isSuccess: true,
    isError: false,
    hasNextPage: false,
    data: { pages: [{ items: mockLaneRows(assetId) }] },
  }),
  segmentsFromPages: (data: { pages: { items: unknown[] }[] }) =>
    data.pages.flatMap((page) => page.items),
}));

vi.mock('@tanstack/react-router', () => ({
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Link: ({ children, params, search, ...rest }: any) => (
    <a
      href={`/assets/${params.assetId}?${new URLSearchParams(search).toString()}`}
      aria-label={rest['aria-label']}
    >
      {children}
    </a>
  ),
}));

vi.mock('@/shared/components/feedback', () => ({
  confirm: (options: unknown) => mockConfirm(options),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${JSON.stringify(vars)}` : key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@/shared/components/ui/primitives', () => ({
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Button: ({ children, onPress, isDisabled }: any) => (
    <button type="button" onClick={onPress} disabled={isDisabled}>
      {children}
    </button>
  ),
  toast: { success: vi.fn(), error: vi.fn() },
}));

vi.mock('@/shared/utils', () => ({
  formatDateTime: (value: string) => value,
}));

import { VoiceSection } from './VoiceSection';

function voice(overrides: Record<string, unknown> = {}) {
  return {
    modality: 'voice',
    evidenceKey: 'vec-s3-0010/hour-1%23seg:H2:0',
    pointer: { vector_index_id: 'vec-s3-0010', vector_key: 'hour-1#seg:H2:0' },
    status: 'active',
    attachedAt: '2026-11-20T10:00:00Z',
    sourceAssetId: 'hour-1',
    authorizedBy: { policyRef: 'live-hour-interviews' },
    ...overrides,
  };
}

function evidence(items: unknown[]) {
  return {
    data: { entityId: 'e-1', items, faceCount: 0, faceCollectionId: '' },
    isLoading: false,
    isError: false,
    isSuccess: true,
  };
}

function voices(items: unknown[]) {
  return { data: items, isLoading: false, isError: false, isSuccess: true };
}

function cluster(overrides: Record<string, unknown> = {}) {
  return {
    globalSpeakerId: 'vs_18',
    number: 18,
    status: 'active',
    boundVia: 'confirmed',
    boundAt: '2026-11-24T09:00:00Z',
    sampleCount: 1,
    sentences: 4,
    speechMs: 12000,
    appearanceCount: 1,
    appearancesTruncated: false,
    appearances: [
      {
        hourAssetId: 'hour-9',
        sourceAssetId: 'source-1',
        assignmentId: 'a1',
        hourSpeakerId: 'H2',
        heardAt: '2026-11-24T08:00:00Z',
        sampleStored: true,
      },
    ],
    ...overrides,
  };
}

function turn(startMs: number, endMs: number, speaker = 'H2', assignment = 'a1') {
  return {
    id: `row-${startMs}`,
    startMs,
    endMs,
    payload: { speaker, speakerAssignmentId: assignment },
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  mockCan.mockReturnValue(true);
  mockHasScope.mockReturnValue(false);
  mockUsePersonVoices.mockReturnValue(voices([]));
  mockLaneRows.mockReturnValue([]);
  mockUseVoiceprintSettings.mockReturnValue({ data: { effective: 'persistent' } });
});

describe('VoiceSection', () => {
  it('renders nothing unless voiceprints persist for the tenant', () => {
    mockUseVoiceprintSettings.mockReturnValue({ data: { effective: 'hour_only' } });
    mockUseEntityEvidence.mockReturnValue(evidence([voice()]));
    const { container } = render(<VoiceSection entityId="e-1" />);
    expect(container).toBeEmptyDOMElement();
  });

  it('counts only active voice bindings and lists their source hours', () => {
    mockUseEntityEvidence.mockReturnValue(
      evidence([
        voice(),
        voice({ evidenceKey: 'k2', sourceAssetId: 'hour-2', attachedAt: '2026-11-21T10:00:00Z' }),
        voice({ evidenceKey: 'k3', status: 'deactivated' }),
        { ...voice({ evidenceKey: 'k4' }), modality: 'celebrity' },
      ])
    );
    render(<VoiceSection entityId="e-1" />);

    expect(screen.getByText('VOICE.TITLE')).toBeInTheDocument();
    expect(screen.getByText('VOICE.COUNT {"count":2}')).toBeInTheDocument();
    expect(screen.getByText('Hour hour-1')).toBeInTheDocument();
    expect(screen.getByText('Hour hour-2')).toBeInTheDocument();
  });

  it('removes voice data after confirmation', async () => {
    mockUseEntityEvidence.mockReturnValue(evidence([voice()]));
    mockConfirm.mockResolvedValue(true);
    render(<VoiceSection entityId="e-1" />);

    await userEvent.click(screen.getByRole('button', { name: 'VOICE.REMOVE' }));

    await waitFor(() => expect(mockMutate).toHaveBeenCalledTimes(1));
  });

  it('does not offer removal without the edit permission', () => {
    mockCan.mockReturnValue(false);
    mockUseEntityEvidence.mockReturnValue(evidence([voice()]));
    render(<VoiceSection entityId="e-1" />);
    expect(screen.queryByRole('button', { name: 'VOICE.REMOVE' })).not.toBeInTheDocument();
  });

  it('shows the empty state only when neither kind of voice data exists', () => {
    mockUseEntityEvidence.mockReturnValue(evidence([]));
    render(<VoiceSection entityId="e-1" />);
    expect(screen.getByText('VOICE.EMPTY')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'VOICE.REMOVE' })).not.toBeInTheDocument();
  });

  it('does not claim emptiness when the clusters read failed', () => {
    mockUseEntityEvidence.mockReturnValue(evidence([]));
    mockUsePersonVoices.mockReturnValue({ data: undefined, isLoading: false, isError: true });
    render(<VoiceSection entityId="e-1" />);
    expect(screen.queryByText('VOICE.EMPTY')).not.toBeInTheDocument();
    expect(screen.getByText('VOICE.CLUSTERS_ERROR')).toBeInTheDocument();
  });

  it('lists a bound cluster with its hour, turn count and a link to the turns', () => {
    mockUseEntityEvidence.mockReturnValue(evidence([]));
    mockUsePersonVoices.mockReturnValue(voices([cluster()]));
    mockLaneRows.mockReturnValue([
      turn(162_000, 170_000),
      turn(171_000, 180_000, 'H1'),
      turn(200_000, 351_000),
      turn(400_000, 410_000, 'H2', 'other-assignment'),
    ]);
    render(<VoiceSection entityId="e-1" />);

    expect(screen.queryByText('VOICE.EMPTY')).not.toBeInTheDocument();
    expect(screen.getByText('VOICE.CLUSTER_TITLE {"number":18}')).toBeInTheDocument();
    expect(screen.getByText('VOICE.TURNS {"count":2}')).toBeInTheDocument();
    expect(
      screen.getByText('VOICE.TURN_RANGE {"start":"00:02:42","end":"00:05:51"}')
    ).toBeInTheDocument();
    const link = screen.getByRole('link', { name: /VOICE.OPEN_AT/ });
    expect(link).toHaveAttribute('href', '/assets/hour-9?t=162&te=351');
    expect(screen.getByText('VOICE.SOURCE {"name":"Hour source-1"}')).toBeInTheDocument();
    // Remove voice data covers the bound clusters too.
    expect(screen.getByRole('button', { name: 'VOICE.REMOVE' })).toBeInTheDocument();
  });

  it('offers unbinding only to identity reviewers and unbinds after confirmation', async () => {
    mockUseEntityEvidence.mockReturnValue(evidence([]));
    mockUsePersonVoices.mockReturnValue(voices([cluster()]));
    const { unmount } = render(<VoiceSection entityId="e-1" />);
    expect(screen.queryByRole('button', { name: 'VOICE.UNBIND' })).not.toBeInTheDocument();
    unmount();

    mockHasScope.mockImplementation((scope: string) => scope === 'reviews.identity:decide');
    mockConfirm.mockResolvedValue(true);
    render(<VoiceSection entityId="e-1" />);
    await userEvent.click(screen.getByRole('button', { name: 'VOICE.UNBIND' }));
    await waitFor(() => expect(mockUnbind).toHaveBeenCalledTimes(1));
    expect(mockUnbind.mock.calls[0][0]).toBe('vs_18');
  });
});
