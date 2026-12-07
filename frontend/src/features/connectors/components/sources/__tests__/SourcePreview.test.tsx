/**
 * The TAMS store preview in the UI:
 * `TamsSourcePreview` loads a live Source with a `duration` and a stopped one with the
 * window's `timerange`, captions what plays and shows the failure state; Add source's
 * Preview view; and the wizard's Sources step, shown only for a type declaring
 * `source_preview` to a holder of `connectors:create`, whose selection opens a large
 * autoplaying player with no Watch control.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { ApiError } from '@/shared/api';
import { isApiUrl } from '@/shared/player/apiAuthentication';

const get = vi.fn();
const rawGet = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (...args: unknown[]) => get(...args),
      raw: () => ({ get: (...args: unknown[]) => rawGet(...args) }),
    },
  };
});

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));

const playerCalls: Array<Record<string, unknown>> = [];
const lastPlayerCall = () => playerCalls[playerCalls.length - 1];
const IDLE = { isReady: false, state: { playing: false, duration: 0 }, error: null };
let playerResult: {
  isReady: boolean;
  state: { playing: boolean; duration: number };
  error: string | null;
} = IDLE;
vi.mock('@/shared/player', () => ({
  useOmakasePlayer: (options: Record<string, unknown>) => {
    playerCalls.push(options);
    return { containerRef: { current: null }, isLoading: false, ...playerResult };
  },
}));
vi.mock('@byomakase/omakase-player/dist/omakase-player.css', () => ({}));

let canCreate = true;
vi.mock('@/authorization', () => ({
  PermissionGate: ({ children, action }: { children: ReactNode; action: string }) =>
    action === 'create' && !canCreate ? null : <>{children}</>,
  usePermission: () => ({
    can: (action: string, subject: string) =>
      action === 'create' && subject === 'Connector' ? canCreate : true,
  }),
}));

vi.mock('@tanstack/react-router', () => ({
  Link: ({ children }: { children: ReactNode }) => <a href="/">{children}</a>,
}));

vi.mock('@/config/awsConfig', async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  getUiDebounceMs: () => 10,
}));

import { TamsSourcePreview } from '../TamsSourcePreview';
import { AddSourceDialog } from '../AddSourceDialog';
import { WizardSourcesStep } from '../WizardSourcesStep';
import { previewCaption, previewIntegrationId, previewLoad } from '../sourcePreview';
import { nextPageToken } from '../../../api/preview';

const INTEGRATION = '0b8f6a2e-1111-4222-8333-944445555666';
const SOURCE = 'aedfa17e-0000-4000-8000-000000000001';
const LIVE = { live: true, timerange: '[100:0_3700:0)', durationSeconds: 3600, spanSeconds: 9000 };
const STOPPED = {
  live: false,
  timerange: '[100:0_3100:0)',
  durationSeconds: 3000,
  spanSeconds: 3000,
};

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

function forbidden() {
  return new ApiError({
    status: 403,
    error: { code: 'FORBIDDEN', message: 'no', correlationId: 'c', timestamp: '' },
  } as never);
}

beforeEach(() => {
  canCreate = true;
  playerResult = IDLE;
  playerCalls.length = 0;
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('preview helpers', () => {
  it('loads a live window as a duration and a stopped one as its range', () => {
    expect(previewLoad(LIVE)).toEqual({ duration: 3600 });
    expect(previewLoad(STOPPED)).toEqual({ timerange: '[100:0_3100:0)' });
    expect(previewLoad({ ...STOPPED, timerange: null })).toBeNull();
  });

  it('captions live, whole and last', () => {
    expect(previewCaption(LIVE)).toEqual({ kind: 'live', seconds: 3600 });
    expect(previewCaption(STOPPED)).toEqual({ kind: 'whole', seconds: 3000 });
    expect(previewCaption({ ...STOPPED, durationSeconds: 3600, spanSeconds: 10800 })).toEqual({
      kind: 'last',
      seconds: 3600,
      totalSeconds: 10800,
    });
  });

  it("reads the integration from the type's integration_reference setting", () => {
    const parameters = [
      { name: 'integrationId', type: 'integration_reference', label: 'Store' },
    ] as never;
    expect(previewIntegrationId(parameters, { integrationId: INTEGRATION })).toBe(INTEGRATION);
    expect(previewIntegrationId(parameters, {})).toBeNull();
    expect(previewIntegrationId([], { integrationId: INTEGRATION })).toBeNull();
  });

  it('reads the next page token from a Link header', () => {
    expect(nextPageToken('</v1/media/tams/preview/x/sources?page=abc>; rel="next"')).toBe('abc');
    expect(nextPageToken(null)).toBeNull();
  });
});

describe('TamsSourcePreview', () => {
  it('plays a live source as a sliding live window, captioned live', async () => {
    get.mockResolvedValue(LIVE);
    wrap(<TamsSourcePreview integrationId={INTEGRATION} sourceRef={SOURCE} autoPlay />);
    expect(await screen.findByTestId('preview-caption')).toHaveTextContent(
      'CONNECTORS.SOURCES.PREVIEW_LIVE'
    );
    expect(get).toHaveBeenCalledWith(`media/tams/preview/${INTEGRATION}/${SOURCE}/window`);
    const last = lastPlayerCall();
    // Absolute under the API base, so it reaches the media Lambda and carries the token.
    expect(last.url).toBe(
      `${window.location.origin}/v1/media/tams/preview/${INTEGRATION}/${SOURCE}/sources/${SOURCE}`
    );
    expect(isApiUrl(last.url as string, '/v1')).toBe(true);
    expect(last.tams).toEqual({ duration: 3600 });
    expect(last.autoPlay).toBe(true);
    expect(last.initialMuted).toBe(true);
  });

  it('plays a stopped source on demand over the window, captioned whole', async () => {
    get.mockResolvedValue(STOPPED);
    wrap(<TamsSourcePreview integrationId={INTEGRATION} sourceRef={SOURCE} />);
    expect(await screen.findByTestId('preview-caption')).toHaveTextContent(
      'CONNECTORS.SOURCES.PREVIEW_WHOLE'
    );
    expect(lastPlayerCall().tams).toEqual({ timerange: '[100:0_3100:0)' });
  });

  it('says a source without media has nothing to play', async () => {
    get.mockResolvedValue({ ...STOPPED, timerange: null, durationSeconds: null });
    wrap(<TamsSourcePreview integrationId={INTEGRATION} sourceRef={SOURCE} />);
    expect(await screen.findByTestId('preview-nothing')).toBeInTheDocument();
    expect(lastPlayerCall().url).toBe('');
  });

  it('shows PREVIEW_FAILED when the player cannot load the media', async () => {
    get.mockResolvedValue(STOPPED);
    playerResult = { ...IDLE, error: 'Failed to load video' };
    wrap(<TamsSourcePreview integrationId={INTEGRATION} sourceRef={SOURCE} />);
    expect(await screen.findByTestId('preview-failed')).toBeInTheDocument();
  });

  it('keeps playing, with no failure, through an error the player recovers from', async () => {
    // A Flow without essence_parameters: Omakase reports "Cannot resolve frames
    // separator" and plays anyway.
    get.mockResolvedValue(STOPPED);
    playerResult = {
      isReady: true,
      state: { playing: true, duration: 3000 },
      error: 'Cannot resolve frames separator',
    };
    wrap(<TamsSourcePreview integrationId={INTEGRATION} sourceRef={SOURCE} />);
    expect(await screen.findByTestId('preview-caption')).toHaveTextContent(
      'CONNECTORS.SOURCES.PREVIEW_WHOLE'
    );
    expect(screen.queryByTestId('preview-failed')).toBeNull();
  });

  it('says the store does not describe the media instead of loading the player', async () => {
    get.mockResolvedValue({
      ...STOPPED,
      unplayable: { code: 'PREVIEW_MEDIA_UNDESCRIBED', message: 'm' },
    });
    wrap(<TamsSourcePreview integrationId={INTEGRATION} sourceRef={SOURCE} />);
    expect(await screen.findByTestId('preview-undescribed')).toHaveTextContent(
      'CONNECTORS.SOURCES.PREVIEW_UNDESCRIBED'
    );
    expect(screen.queryByTestId('preview-nothing')).toBeNull();
    expect(lastPlayerCall().url).toBe('');
  });

  it('shows PREVIEW_FAILED on a 403', async () => {
    get.mockRejectedValue(forbidden());
    wrap(<TamsSourcePreview integrationId={INTEGRATION} sourceRef={SOURCE} />);
    expect(await screen.findByTestId('preview-failed')).toHaveTextContent(
      'CONNECTORS.SOURCES.PREVIEW_FAILED'
    );
  });
});

describe('AddSourceDialog Preview', () => {
  function renderDialog(integrationId: string | null) {
    get.mockImplementation((path: string) =>
      path.endsWith('/window')
        ? Promise.resolve(LIVE)
        : Promise.resolve({
            data: { items: [{ sourceRef: SOURCE, label: 'Programme' }], nextCursor: null },
          })
    );
    return wrap(
      <AddSourceDialog
        connectorId="c-1"
        isOpen
        onClose={vi.fn()}
        watchedRefs={new Set()}
        integrationId={integrationId}
      />
    );
  }

  it('previews a source in a third view, with Back and Watch', async () => {
    renderDialog(INTEGRATION);
    await userEvent.click(await screen.findByTestId('available-source-preview'));
    expect(await screen.findByTestId('tams-source-preview')).toBeInTheDocument();
    expect(screen.getByTestId('source-preview-watch')).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('source-preview-back'));
    expect(await screen.findByTestId('available-sources')).toBeInTheDocument();
  });

  it('offers no Preview to a user with only connectors:update', async () => {
    canCreate = false;
    renderDialog(INTEGRATION);
    await screen.findByTestId('available-source');
    expect(screen.queryByTestId('available-source-preview')).toBeNull();
  });

  it('offers no Preview for a type that does not declare source_preview', async () => {
    renderDialog(null);
    await screen.findByTestId('available-source');
    expect(screen.queryByTestId('available-source-preview')).toBeNull();
  });
});

describe('WizardSourcesStep', () => {
  function sourcesAnswer(items: unknown[], link: string | null = null) {
    rawGet.mockResolvedValue({
      json: async () => items,
      headers: new Headers(link ? { link } : {}),
    });
  }

  it('lists nothing until the settings name an integration', () => {
    wrap(<WizardSourcesStep integrationId={null} />);
    expect(screen.getByTestId('wizard-sources-needs-integration')).toBeInTheDocument();
    expect(rawGet).not.toHaveBeenCalled();
  });

  it('opens a large autoplaying preview with the heading and the watch-later note', async () => {
    sourcesAnswer([{ id: SOURCE, label: 'Programme' }]);
    get.mockResolvedValue(LIVE);
    wrap(<WizardSourcesStep integrationId={INTEGRATION} />);
    await userEvent.click(await screen.findByTestId('wizard-source'));
    const panel = await screen.findByTestId('wizard-source-preview');
    expect(panel).toHaveTextContent('CONNECTORS.WIZARD.SOURCES_PREVIEW_HEADING');
    expect(screen.getByTestId('wizard-sources-watch-later')).toHaveTextContent(
      'CONNECTORS.WIZARD.SOURCES_WATCH_LATER'
    );
    await waitFor(() => expect(lastPlayerCall().autoPlay).toBe(true));
    expect(String(rawGet.mock.calls[0][0])).toBe(
      `media/tams/preview/${INTEGRATION}/sources?limit=50`
    );
    // No Watch control in the wizard: watching happens from Add source afterwards.
    expect(screen.queryByText('CONNECTORS.SOURCES.WATCH')).toBeNull();
    expect(screen.queryByRole('button', { name: /WATCH_ARIA/ })).toBeNull();
  });
});
