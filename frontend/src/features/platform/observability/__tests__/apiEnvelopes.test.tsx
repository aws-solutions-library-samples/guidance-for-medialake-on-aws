/**
 * Wire-envelope fidelity for the observability API hooks.
 *
 * **Why these tests exist, and why they mock the HTTP client rather than the
 * hooks.** Two bugs shipped in this feature that every existing test was blind to,
 * because tests here conventionally mock the feature's own hooks — which is exactly
 * the layer both bugs lived in:
 *
 * 1. `useDlqGroups` read `data.items` where the endpoint returns `data.groups`, so
 *    the inbox rendered "no failed messages" on every deployment while five hundred
 *    messages sat in the store. `undefined` is not an error; it is an empty inbox.
 * 2. The replay button was gated on `replayTargetUrl`, a field the API deliberately
 *    never returns, so replay was permanently disabled — on replayable messages,
 *    with a banner asserting there was nowhere to send them.
 *
 * Both type-checked. Both passed every test. Both were found by calling the real
 * API. So these tests feed the hooks **captured real response bodies** (from a live
 * a live deployment) and assert on what the hook hands to a component.
 * If the backend envelope changes shape, or a hook starts reading a key that is not
 * there, this file is what fails.
 *
 * The fixtures are inline rather than loaded from disk so a reviewer can see the
 * exact wire shape being pinned, and they must be updated from a real response —
 * never edited to make a test pass.
 */

import { describe, expect, it, vi } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const mockGet = vi.fn();
const mockPost = vi.fn();

vi.mock('@/shared/api', async () => {
  const actual = await vi.importActual<typeof import('@/shared/api')>('@/shared/api');
  return {
    ...actual,
    api: {
      get: (...args: unknown[]) => mockGet(...args),
      post: (...args: unknown[]) => mockPost(...args),
    },
  };
});

import {
  useDlqEvents,
  useDlqEvent,
  useDlqGroupAction,
  useDlqGroupDryRun,
  useDlqGroupEvents,
  useDlqGroups,
} from '../api';

// Captured wire bodies (captured from a live deployment). Trimmed to one entry each;
// keys are verbatim.

const GROUPS_RESPONSE = {
  data: {
    groups: [
      {
        groupId: 'R1JPVVAjYXVkaXQjVU5LTk9XTg',
        domain: 'audit',
        errorCode: 'UNKNOWN',
        count: 500,
        replayableCount: 500,
        severity: 'MEDIUM',
        firstSeenAt: '2026-07-29T19:01:44.751426+00:00',
        lastSeenAt: '2026-07-29T23:59:01.000000+00:00',
      },
    ],
    // Post-filter: totalItems counts the items behind the groups actually
    // returned, while capped reports whether the *scope* hit the server ceiling
    // before filtering. This response was unfiltered, so both describe all 500.
    totalItems: 500,
    capped: true,
  },
  meta: { requestId: 'r-1', timestamp: '2026-07-30T00:00:00Z' },
};

const EVENTS_RESPONSE = {
  data: {
    items: [
      {
        eventId: 'RExRRVZFTlQjYXVkaXQjcHJvY2Vzc2luZyM5MjA5',
        tenantId: '',
        domain: 'audit',
        queueName: 'ex2-dev-audit-ingest-dlq',
        dlqKind: 'redrive',
        errorCode: 'UNKNOWN',
        retryability: 'retryable',
        failureClass: 'processing',
        severity: 'MEDIUM',
        status: 'pending',
        attemptCount: 1,
        firstSeenAt: '2026-07-29T19:01:44.751426+00:00',
        lastSeenAt: '2026-07-29T19:01:44.751426+00:00',
        payloadTruncated: false,
        taxonomyVersion: 1,
        replayRefusal: null,
        discardRefusal: null,
      },
    ],
    pagination: { nextCursor: 'eyJQSyI6IlBMQVRGT1JNIn0', hasMore: true, pageSize: 50 },
  },
  meta: { requestId: 'r-2', timestamp: '2026-07-30T00:00:00Z' },
};

const EVENT_DETAIL_RESPONSE = {
  data: {
    ...EVENTS_RESPONSE.data.items[0],
    originalMessage: '{"detail": {"tenant_id": "t-1"}}',
    messageAttributes: { tenant_id: { stringValue: 't-1' } },
    retryHistory: [
      {
        at: '2026-07-29T19:01:44.751426+00:00',
        errorCode: 'UNKNOWN',
        retryability: 'retryable',
      },
    ],
    discardReason: null,
    resolvedAt: null,
    resolvedBy: null,
  },
  meta: { requestId: 'r-3', timestamp: '2026-07-30T00:00:00Z' },
};

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

describe('useDlqGroups against the captured groups envelope', () => {
  it('reads data.groups — the regression that emptied the inbox', async () => {
    mockGet.mockResolvedValueOnce(GROUPS_RESPONSE);
    const { result } = renderHook(() => useDlqGroups(), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    // The whole envelope, not a bare list: totalItems and capped are load-bearing.
    expect(result.current.data?.groups).toHaveLength(1);
    expect(result.current.data?.totalItems).toBe(500);
    expect(result.current.data?.capped).toBe(true);
  });

  it('surfaces replayableCount — the "12 of 44" number', async () => {
    mockGet.mockResolvedValueOnce(GROUPS_RESPONSE);
    const { result } = renderHook(() => useDlqGroups(), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    expect(result.current.data?.groups[0].replayableCount).toBe(500);
  });
});

describe('useDlqEvents against the captured list envelope', () => {
  it('keeps the pagination block — discarding it made groups silently truncate', async () => {
    mockGet.mockResolvedValueOnce(EVENTS_RESPONSE);
    const { result } = renderHook(() => useDlqEvents({}), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    expect(result.current.data?.items).toHaveLength(1);
    expect(result.current.data?.pagination.nextCursor).toBeTruthy();
    expect(result.current.data?.pagination.hasMore).toBe(true);
  });

  it('does not fetch when disabled — collapsed rows must not query', () => {
    mockGet.mockClear();
    renderHook(() => useDlqEvents({}, { enabled: false }), { wrapper });
    expect(mockGet).not.toHaveBeenCalled();
  });
});

describe('the item shape a component receives', () => {
  it('carries the refusal fields the replay gate must read', async () => {
    mockGet.mockResolvedValueOnce(EVENTS_RESPONSE);
    const { result } = renderHook(() => useDlqEvents({}), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    const item = result.current.data?.items[0];
    // `null` means available. The previous gate read `replayTargetUrl`, which is
    // absent by design — asserting its absence here keeps anyone from gating on it
    // again and calling the resulting always-disabled button type-safe.
    expect(item).toHaveProperty('replayRefusal', null);
    expect(item).toHaveProperty('discardRefusal', null);
    expect(item).not.toHaveProperty('replayTargetUrl');
  });

  it('returns retryHistory as objects, not strings', async () => {
    mockGet.mockResolvedValueOnce(EVENT_DETAIL_RESPONSE);
    const { result } = renderHook(() => useDlqEvent('some-id'), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    const attempt = result.current.data?.retryHistory?.[0];
    expect(attempt).toMatchObject({ errorCode: 'UNKNOWN', retryability: 'retryable' });
    expect(typeof attempt?.at).toBe('string');
  });

  it('preserves customer payload keys verbatim (no camelCasing of message attributes)', async () => {
    mockGet.mockResolvedValueOnce(EVENT_DETAIL_RESPONSE);
    const { result } = renderHook(() => useDlqEvent('some-id'), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    // The producer wrote `tenant_id`; the operator must see `tenant_id`. A payload
    // that comes back re-cased is not the payload that failed.
    expect(result.current.data?.messageAttributes).toHaveProperty('tenant_id');
  });
});

describe('useDlqGroupEvents — the paged group drill-down', () => {
  const PAGE_TWO = {
    data: {
      items: [
        {
          ...EVENTS_RESPONSE.data.items[0],
          eventId: 'RExRRVZFTlQjYXVkaXQjcHJvY2Vzc2luZyM5MjEw',
        },
      ],
      pagination: { nextCursor: null, hasMore: false, pageSize: 50 },
    },
    meta: { requestId: 'r-4', timestamp: '2026-07-30T00:00:00Z' },
  };

  it('accumulates pages in the cache and follows the server cursor', async () => {
    mockGet.mockReset();
    mockGet.mockResolvedValueOnce(EVENTS_RESPONSE).mockResolvedValueOnce(PAGE_TWO);
    const { result } = renderHook(() => useDlqGroupEvents('g-1'), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.hasNextPage).toBe(true);

    result.current.fetchNextPage();
    await waitFor(() => expect(result.current.data?.pages).toHaveLength(2));

    // The second request carries the first page's cursor and the group id.
    const secondPath = mockGet.mock.calls[1][0] as string;
    expect(secondPath).toContain('groupId=g-1');
    expect(secondPath).toContain(`cursor=${EVENTS_RESPONSE.data.pagination.nextCursor}`);

    // Flattened, the two pages are the full member list with distinct ids — the
    // hand-rolled accumulator this replaced could repeat an item across pages.
    const shown = result.current.data?.pages.flatMap((page) => page.items) ?? [];
    expect(shown.map((item) => item.eventId)).toHaveLength(2);
    expect(new Set(shown.map((item) => item.eventId)).size).toBe(2);
    expect(result.current.hasNextPage).toBe(false);
  });

  it('keeps loaded pages when a load-more fails — failing page 2 must not wipe page 1', async () => {
    mockGet.mockReset();
    mockGet
      .mockResolvedValueOnce(EVENTS_RESPONSE)
      .mockRejectedValueOnce(new Error('boom'))
      .mockRejectedValueOnce(new Error('boom'));
    const { result } = renderHook(() => useDlqGroupEvents('g-1'), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    result.current.fetchNextPage();
    await waitFor(() => expect(result.current.isError).toBe(true));

    expect(result.current.data?.pages).toHaveLength(1);
    expect(result.current.data?.pages[0].items).toHaveLength(1);
  });

  it('forwards the status filter, so the drill-down lists what the row counted', async () => {
    mockGet.mockReset();
    mockGet.mockResolvedValueOnce(PAGE_TWO);
    const { result } = renderHook(() => useDlqGroupEvents('g-1', { status: 'pending' }), {
      wrapper,
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    const path = mockGet.mock.calls[0][0] as string;
    expect(path).toContain('status=pending');
  });

  it('does not fetch when disabled — collapsed rows must not query', () => {
    mockGet.mockReset();
    renderHook(() => useDlqGroupEvents('g-1', {}, { enabled: false }), { wrapper });
    expect(mockGet).not.toHaveBeenCalled();
  });
});

describe('useDlqGroupDryRun', () => {
  it('sends dryRun in the query string, where the replay endpoint reads it', async () => {
    mockPost.mockResolvedValueOnce({
      data: {
        groupId: 'g-1',
        dryRun: true,
        matched: 44,
        eligible: 12,
        ineligible: 32,
        capped: false,
      },
    });
    const { result } = renderHook(() => useDlqGroupDryRun(), { wrapper });
    result.current.mutate({ groupId: 'g-1', action: 'replay' });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    const [path, body] = mockPost.mock.calls[0] as [string, Record<string, unknown>];
    // The edge authorizer cannot read a body, so replay's dryRun travels in the
    // URL. Sending it only in the body made a dry-run replay execute for real.
    expect(path).toContain('dryRun=true');
    expect(body).toMatchObject({ dryRun: true });
    expect(result.current.data?.eligible).toBe(12);
  });
});

describe('group actions carry the inbox tenant scope', () => {
  // The inbox spans tenants. A tenant filter narrows the group's count and its
  // drill-down, so an action from that row must act on the same members — the
  // tenant travels in the query string, where the server reads the scope.
  it('sends tenantId on a group action when the inbox is filtered', async () => {
    mockPost.mockResolvedValueOnce({
      data: { groupId: 'g-1', summary: { discarded: 1 }, results: [], capped: false },
    });
    const { result } = renderHook(() => useDlqGroupAction(), { wrapper });
    result.current.mutate({ groupId: 'g-1', action: 'discard', reason: 'dup', tenantId: 't-a' });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    const [path] = mockPost.mock.calls[mockPost.mock.calls.length - 1] as [string];
    expect(path).toContain('/dlq/groups/g-1/discard?tenantId=t-a');
  });

  it('sends no tenantId when the inbox spans tenants', async () => {
    mockPost.mockResolvedValueOnce({
      data: { groupId: 'g-1', summary: {}, results: [], capped: false },
    });
    const { result } = renderHook(() => useDlqGroupAction(), { wrapper });
    result.current.mutate({ groupId: 'g-1', action: 'replay' });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    const [path] = mockPost.mock.calls[mockPost.mock.calls.length - 1] as [string];
    expect(path).not.toContain('tenantId');
  });

  it('keeps both dryRun and tenantId on a dry run', async () => {
    mockPost.mockResolvedValueOnce({
      data: { groupId: 'g-1', dryRun: true, matched: 1, eligible: 1, ineligible: 0, capped: false },
    });
    const { result } = renderHook(() => useDlqGroupDryRun(), { wrapper });
    result.current.mutate({ groupId: 'g-1', action: 'replay', tenantId: 't-a' });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    const [path] = mockPost.mock.calls[mockPost.mock.calls.length - 1] as [string];
    expect(path).toContain('dryRun=true');
    expect(path).toContain('tenantId=t-a');
  });
});
