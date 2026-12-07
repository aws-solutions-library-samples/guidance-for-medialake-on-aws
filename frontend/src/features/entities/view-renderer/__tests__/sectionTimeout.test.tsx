/**
 * Per-section fetch timeout.
 *
 * No per-request timeout pattern existed in this repo — only the global 30s Ky
 * timeout in `shared/api/apiClient.ts`, which is far too long for a *degraded
 * section*: 30 seconds of spinner is not a degraded state, it is a hang. Section
 * reads therefore carry their own ~8s `AbortSignal.timeout`, and a section that
 * blows it surfaces its own error/retry state. The page is never involved.
 *
 * `sectionTimeoutSignal` takes an override so the timeout PATH is testable:
 * `AbortSignal.timeout` runs on a native timer that fake timers do not advance,
 * so a real 8-second wait would be the only alternative. The BUDGET is asserted
 * separately against the exported constant.
 *
 * The `FetchingSection` harness below stands in for the data-driven
 * sections (the registry currently ships stubs, which fetch nothing) — it is the
 * wiring those sections will use: hook → `isError` → `SectionErrorState`.
 */

import { render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mockGet = vi.hoisted(() => vi.fn());

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (url: string, options?: { signal?: AbortSignal }) => mockGet(url, options),
    },
  };
});

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@/i18n/i18n', () => ({ default: { t: (key: string) => key } }));

import {
  SECTION_FETCH_TIMEOUT_MS,
  composeSectionSignal,
  sectionTimeoutSignal,
  useSectionAssets,
  useSectionRelationships,
} from '../../api';
import { COMPONENT_REGISTRY } from '../registry';
import { SectionErrorState, ViewSection } from '../ViewSection';
import type { ViewComponentProps } from '../componentContract';

const ENTITY_ID = 'ent-1';
const TELEMETRY = { entityId: ENTITY_ID, entityType: 'person', rung: 'tenant', version: 1 };

/** A fetch that only ever settles by abort — exactly what a hung backend does. */
function hangUntilAborted(_url: string, options?: { signal?: AbortSignal }) {
  return new Promise((_resolve, reject) => {
    options?.signal?.addEventListener('abort', () =>
      reject(new DOMException('The operation was aborted.', 'TimeoutError'))
    );
  });
}

/**
 * The wiring a real data-driven section uses: a section query, and its error
 * state rendered inline with a retry that re-runs only that query.
 */
function FetchingSection({ entityId }: ViewComponentProps) {
  const { isError, refetch } = useSectionRelationships(
    entityId,
    { relationshipType: 'appearsIn', direction: 'outgoing' },
    { timeoutMs: 20 }
  );
  if (isError) return <SectionErrorState onRetry={() => void refetch()} />;
  return <div data-testid="section-rows" />;
}

function renderSections(children: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return {
    client,
    ...render(<QueryClientProvider client={client}>{children}</QueryClientProvider>),
  };
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe('section fetch budget', () => {
  it('is 8s — an order of magnitude tighter than the global 30s Ky timeout', () => {
    expect(SECTION_FETCH_TIMEOUT_MS).toBe(8_000);
  });

  it('hands out a live (not-yet-aborted) AbortSignal by default', () => {
    const signal = sectionTimeoutSignal();
    expect(signal).toBeInstanceOf(AbortSignal);
    expect(signal.aborted).toBe(false);
  });

  it('aborts once the budget elapses', async () => {
    const signal = sectionTimeoutSignal(10);
    await waitFor(() => expect(signal.aborted).toBe(true));
  });

  it('passes an abort signal on every section read', async () => {
    mockGet.mockResolvedValue({
      data: { items: [], pagination: { nextCursor: null, hasMore: false, pageSize: 25 } },
      meta: { summary: { total: 0 } },
    });

    function Probe() {
      useSectionRelationships(ENTITY_ID, { relationshipType: 'appearsIn', direction: 'outgoing' });
      useSectionAssets(ENTITY_ID, { assetType: 'video' });
      return null;
    }
    renderSections(<Probe />);

    await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(2));
    for (const [, options] of mockGet.mock.calls) {
      expect(options?.signal).toBeInstanceOf(AbortSignal);
    }
  });
});

/**
 * The section budget is not the only reason to abort. React Query owns its own
 * cancellation — unmount, query-key change, `cancelQueries` — and passing only the
 * timeout signal would DROP it, leaving an abandoned section's request alive until
 * the 8s budget expired. Both paths have to reach the fetch, so they are composed.
 */
describe('composed section signal', () => {
  it('aborts when the query signal aborts', () => {
    const controller = new AbortController();
    const composed = composeSectionSignal(controller.signal);
    expect(composed.aborted).toBe(false);
    controller.abort();
    expect(composed.aborted).toBe(true);
  });

  it('aborts when the section budget elapses', async () => {
    const controller = new AbortController();
    const composed = composeSectionSignal(controller.signal, 10);
    await waitFor(() => expect(composed.aborted).toBe(true));
    // The query signal is untouched — the timeout is the section's own budget.
    expect(controller.signal.aborted).toBe(false);
  });

  it('falls back to the timeout signal alone where AbortSignal.any is missing', async () => {
    const original = (AbortSignal as unknown as { any?: unknown }).any;
    // jsdom / older Node builds: a missing API must degrade, never throw.
    delete (AbortSignal as unknown as { any?: unknown }).any;
    try {
      const composed = composeSectionSignal(new AbortController().signal, 10);
      expect(composed).toBeInstanceOf(AbortSignal);
      await waitFor(() => expect(composed.aborted).toBe(true));
    } finally {
      (AbortSignal as unknown as { any?: unknown }).any = original;
    }
  });

  it("carries React Query's cancellation through to the in-flight request", async () => {
    mockGet.mockImplementation(hangUntilAborted);

    function Probe() {
      useSectionRelationships(ENTITY_ID, { relationshipType: 'appearsIn', direction: 'outgoing' });
      return null;
    }
    const { client } = renderSections(<Probe />);

    await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(1));
    const signal = mockGet.mock.calls[0][1]?.signal as AbortSignal;
    expect(signal.aborted).toBe(false);

    await client.cancelQueries({ queryKey: ['entities', ENTITY_ID, 'sections'] });
    expect(signal.aborted).toBe(true);
  });
});

describe('a timed-out section', () => {
  const original = COMPONENT_REGISTRY['relationship-list'];

  beforeEach(() => {
    COMPONENT_REGISTRY['relationship-list'] = FetchingSection;
  });

  afterEach(() => {
    COMPONENT_REGISTRY['relationship-list'] = original;
  });

  it('surfaces the section error/retry state, never a page failure', async () => {
    mockGet.mockImplementation(hangUntilAborted);

    renderSections(
      <ViewSection
        section={{ id: 'hangs', component: 'relationship-list', label: 'Appears in' }}
        entityId={ENTITY_ID}
        telemetry={TELEMETRY}
      />
    );

    await waitFor(() => expect(screen.getByTestId('section-error')).toBeInTheDocument());
    // The frame survives — this is a degraded SECTION, not a broken page.
    expect(screen.getByTestId('view-section-hangs')).toBeInTheDocument();
    expect(screen.getByText('VIEW_RENDERER.SECTION_LOAD_FAILED')).toBeInTheDocument();
    expect(screen.getByText('common:ACTIONS.RETRY')).toBeInTheDocument();
  });

  it('leaves its sibling sections rendering', async () => {
    mockGet.mockImplementation(hangUntilAborted);

    renderSections(
      <>
        <ViewSection
          section={{ id: 'hangs', component: 'relationship-list', label: 'Appears in' }}
          entityId={ENTITY_ID}
          telemetry={TELEMETRY}
        />
        <ViewSection
          section={{ id: 'fine', component: 'metadata-table', label: 'Details' }}
          entityId={ENTITY_ID}
          telemetry={TELEMETRY}
        />
      </>
    );

    await waitFor(() => expect(screen.getByTestId('section-error')).toBeInTheDocument());
    expect(screen.getByTestId('view-section-fine')).toBeInTheDocument();
    // `metadata-table` is a real component, and this definition
    // binds no namespace — so the sibling's content is its own unbound state
    // rather than the stub, which is still the point: the sibling RENDERED.
    expect(screen.getByTestId('metadata-unbound-fine')).toBeInTheDocument();
  });

  it('recovers on retry when the backend answers the second time', async () => {
    mockGet.mockImplementationOnce(hangUntilAborted).mockResolvedValue({
      data: { items: [], pagination: { nextCursor: null, hasMore: false, pageSize: 25 } },
      meta: { summary: { total: 0 } },
    });

    renderSections(
      <ViewSection
        section={{ id: 'hangs', component: 'relationship-list', label: 'Appears in' }}
        entityId={ENTITY_ID}
        telemetry={TELEMETRY}
      />
    );

    await waitFor(() => expect(screen.getByTestId('section-error')).toBeInTheDocument());
    screen.getByText('common:ACTIONS.RETRY').click();
    await waitFor(() => expect(screen.getByTestId('section-rows')).toBeInTheDocument());
  });
});
