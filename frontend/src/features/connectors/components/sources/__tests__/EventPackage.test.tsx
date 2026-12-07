/**
 * The TAMS package notices and the per-source status of a connector that publishes events:
 * Install when the package is not
 * installed, Reinstall when one of its pipelines is gone, nothing when both exist; each
 * rule's "registered up to", the waiting warning, and "Process again from".
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { ApiError } from '@/shared/api';
import type { ConnectorSource } from '../../../types';

const get = vi.fn();
const post = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (...args: unknown[]) => get(...args),
      post: (...args: unknown[]) => post(...args),
    },
  };
});

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));

vi.mock('@tanstack/react-router', () => ({
  Link: ({
    children,
    to,
    params,
    search,
    ...rest
  }: {
    children: ReactNode;
    to: string;
    params?: Record<string, string>;
    search?: Record<string, string>;
  }) => {
    let href = to;
    for (const [key, value] of Object.entries(params ?? {})) href = href.replace(`$${key}`, value);
    const query = new URLSearchParams(search ?? {}).toString();
    return (
      <a href={query ? `${href}?${query}` : href} {...rest}>
        {children}
      </a>
    );
  },
}));

const assets: Record<string, unknown> = {};
vi.mock('@/features/assets/api', () => ({
  useAsset: (id: string | null | undefined) => ({ data: id ? assets[id] : undefined }),
}));

vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));

const toastSuccess = vi.fn();
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return { ...actual, toast: { success: (...a: unknown[]) => toastSuccess(...a), error: vi.fn() } };
});

import { ConnectorSourcesSection } from '../ConnectorSourcesSection';
import { derivationIntervalSeconds, eventsWaiting } from '../sourceAssetProgress';
import { localInputToNs, toLocalInput } from '../sourceTime';
import { eventPackageFor } from '../../../config/eventPackages';

const HOUR_NS = 3_600_000_000_000n;
const T0 = 1_791_564_000_000_000_000n;

function notFound(): ApiError {
  return new ApiError({
    status: 404,
    error: { code: 'NOT_FOUND', message: 'not installed', correlationId: 'c', timestamp: '' },
  } as never);
}

const source: ConnectorSource = {
  sourceRef: 'aedfa17e-0000-0000-0000-000000000001',
  label: 'Programme',
  assetId: 'ast-1',
  liveness: 'live',
  head: (T0 + 3n * HOUR_NS).toString(),
  config: { derivationMethod: 'interval', derivationEverySeconds: 3600 },
} as unknown as ConnectorSource;

let installation: unknown = null;
let missingPipeline: string | null = null;

function routeGet(path: string) {
  if (path === 'connectors/c-1/sources') return Promise.resolve({ data: { items: [source] } });
  if (path === 'templates/installations/package/tams-default-pipelines') {
    return installation ? Promise.resolve({ data: installation }) : Promise.reject(notFound());
  }
  if (path.startsWith('pipelines/')) {
    return path === `pipelines/${missingPipeline}`
      ? Promise.reject(notFound())
      : Promise.resolve({ data: {} });
  }
  return Promise.reject(new Error(`unexpected GET ${path}`));
}

function installed() {
  return {
    installed: true,
    installedResources: [
      {
        kind: 'pipeline',
        resourceRef: 'default-tams-pipeline',
        runtimeResourceId: 'pl-default',
        state: 'live',
      },
      {
        kind: 'pipeline',
        resourceRef: 'tams-webhook-pipeline',
        runtimeResourceId: 'pl-webhook',
        state: 'live',
      },
    ],
  };
}

function renderSection(capabilities: string[] = ['sources', 'publish_events']) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ConnectorSourcesSection
        connectorId="c-1"
        connectorType="tams"
        capabilities={capabilities as never}
      />
    </QueryClientProvider>
  );
}

describe('event package helpers', () => {
  it('names the package only for a type that publishes events', () => {
    expect(eventPackageFor('tams', ['sources'])).toBeNull();
    expect(eventPackageFor('s3', ['publish_events'])).toBeNull();
    expect(eventPackageFor('tams', ['publish_events'])?.packageId).toBe('tams-default-pipelines');
  });

  it('waits when published media is more than one range ahead', () => {
    const until = T0.toString();
    expect(eventsWaiting((T0 + HOUR_NS).toString(), until, null, 3600)).toBe(false);
    expect(eventsWaiting((T0 + HOUR_NS + 1n).toString(), until, null, 3600)).toBe(true);
    // Before any range: the first may close up to two intervals after the start.
    expect(eventsWaiting((T0 + 2n * HOUR_NS).toString(), null, until, 3600)).toBe(false);
    expect(eventsWaiting((T0 + 3n * HOUR_NS).toString(), null, until, 3600)).toBe(true);
    // A source that is not divided never waits.
    expect(eventsWaiting((T0 + 9n * HOUR_NS).toString(), until, null, null)).toBe(false);
  });

  it('reads the interval only from an interval derivation', () => {
    expect(derivationIntervalSeconds({ derivationMethod: 'none' })).toBeNull();
    expect(
      derivationIntervalSeconds({ derivationMethod: 'interval', derivationEverySeconds: 600 })
    ).toBe(600);
  });

  it('round-trips a local time to nanoseconds', () => {
    const ms = Date.UTC(2026, 10, 12, 9, 30);
    const ns = localInputToNs(toLocalInput(ms));
    expect(ns).toBe((BigInt(ms) * 1_000_000n).toString());
    expect(localInputToNs('')).toBeNull();
  });
});

describe('ConnectorSourcesSection with the TAMS package', () => {
  beforeEach(() => {
    get.mockImplementation((path: string) => routeGet(path));
    installation = null;
    missingPipeline = null;
    for (const key of Object.keys(assets)) delete assets[key];
  });
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it('says the package is not installed, with Install opening it in the catalog', async () => {
    renderSection();
    const notice = await screen.findByTestId('event-package-not-installed');
    expect(notice).toHaveTextContent('CONNECTORS.TAMS_PACKAGE.NOT_INSTALLED');
    expect(screen.getByTestId('event-package-action').getAttribute('href')).toBe(
      '/workflows/templates/tams-default-pipelines?plane=package'
    );
  });

  it('shows nothing when the package and both pipelines are installed', async () => {
    installation = installed();
    renderSection();
    await screen.findByTestId('connector-source-row');
    await waitFor(() => expect(get).toHaveBeenCalledWith('pipelines/pl-webhook'));
    expect(screen.queryByTestId('event-package-not-installed')).toBeNull();
    expect(screen.queryByTestId('event-package-pipeline-missing')).toBeNull();
  });

  it('offers Reinstall when an installed pipeline was deleted', async () => {
    installation = installed();
    missingPipeline = 'pl-webhook';
    renderSection();
    const notice = await screen.findByTestId('event-package-pipeline-missing');
    expect(notice).toHaveTextContent('TAMS Webhook Pipeline');
    expect(notice).not.toHaveTextContent('Default TAMS Pipeline');
    expect(screen.getByTestId('event-package-action')).toHaveTextContent(
      'CONNECTORS.TAMS_PACKAGE.REINSTALL'
    );
  });

  it('shows no notice for a version that publishes no events', async () => {
    renderSection(['sources']);
    await screen.findByTestId('connector-source-row');
    expect(screen.queryByTestId('event-package-not-installed')).toBeNull();
    expect(get).not.toHaveBeenCalledWith('templates/installations/package/tams-default-pipelines');
  });

  it('shows each rule registered up to and the waiting warning with the runs link', async () => {
    installation = installed();
    assets['ast-1'] = {
      mediaTimeline: { start: T0.toString(), head: (T0 + 3n * HOUR_NS).toString() },
      derivedRanges: [
        { ruleId: 'interval-3600', from: T0.toString(), until: (T0 + HOUR_NS).toString() },
      ],
    };
    renderSection();
    await screen.findByTestId('connector-source-registered-until');
    const waiting = await screen.findByTestId('connector-source-waiting');
    expect(waiting).toHaveTextContent('CONNECTORS.TAMS_PACKAGE.WAITING');
    expect(screen.getByTestId('connector-source-view-runs').getAttribute('href')).toBe(
      '/workflows/executions?pipelineId=pl-default'
    );
  });

  it('processes a source again from the chosen time', async () => {
    installation = installed();
    post.mockResolvedValue({ data: { published: 1 } });
    assets['ast-1'] = {
      mediaTimeline: { start: T0.toString(), head: (T0 + 3n * HOUR_NS).toString() },
      derivedRanges: [{ ruleId: 'r', from: T0.toString(), until: (T0 + 2n * HOUR_NS).toString() }],
    };
    renderSection();
    await userEvent.click(await screen.findByTestId('connector-source-reprocess-btn'));
    await userEvent.click(screen.getByTestId('confirm-reprocess-source'));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    const [path, body] = post.mock.calls[0] as [string, { since: string }];
    expect(path).toBe(`connectors/c-1/sources/${source.sourceRef}/republish`);
    // Defaults to one range before the latest registered end, at minute precision.
    const expected = (T0 + HOUR_NS) / 60_000_000_000n;
    expect(BigInt(body.since) / 60_000_000_000n).toBe(expected);
    expect(toastSuccess).toHaveBeenCalled();
  });
});
