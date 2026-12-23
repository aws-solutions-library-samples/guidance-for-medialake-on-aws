/**
 * Platform observability API hooks.
 *
 * **No polling, deliberately.** Every other health surface in this app refetches on
 * an interval — the service-health page every 30 seconds. That is affordable when
 * the server just reads a cached value, but each of these requests composes health
 * from CloudWatch, so an idle open tab would bill for data nobody is reading. These
 * hooks fetch on mount, on window change, and when an operator presses refresh.
 * Every payload carries `observedAt` so the UI can show how old the answer is
 * rather than implying it is live.
 *
 * The server caches metric reads for 30 seconds, which is what makes a refresh
 * press cheap enough to offer freely.
 *
 * Paths are prefix-relative (no leading slash) per the Ky `prefixUrl` convention.
 */

import { useMemo } from 'react';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, type ApiListResponse, type ApiResponse } from '@/shared/api';
import { logger } from '@/utils/logger';
import type {
  CurrentHealthResponse,
  DlqEvent,
  DlqGroupActionResponse,
  DlqGroupDryRunResponse,
  DlqGroupsResponse,
  DomainHealthResponse,
  MarkerRequestKind,
  MarkersResponse,
  MetricsResponse,
  ObservabilitySpan,
  QueuesResponse,
  SelfTestResponse,
  ServiceDetailResponse,
  TimelineResponse,
} from '../types';
import { spanQuery } from '../utils/span';

const BASE = 'platform/observability';

/**
 * How long a composed answer is considered fresh in the client.
 *
 * Matched to the server's own 30-second metric cache: a refetch inside that window
 * would return a byte-identical payload, so treating it as fresh costs nothing and
 * stops a remount from issuing a pointless request.
 */
const STALE_MS = 30_000;

export const observabilityKeys = {
  all: ['platform', 'observability'] as const,
  timeline: (window: ObservabilitySpan) => [...observabilityKeys.all, 'timeline', window] as const,
  markers: (window: ObservabilitySpan, kind: MarkerRequestKind) =>
    [...observabilityKeys.all, 'markers', kind, window] as const,
  health: (window: ObservabilitySpan) => [...observabilityKeys.all, 'health', window] as const,
  domain: (domain: string, window: ObservabilitySpan) =>
    [...observabilityKeys.all, 'domain', domain, window] as const,
  service: (domain: string, window: ObservabilitySpan) =>
    [...observabilityKeys.all, 'service', domain, window] as const,
  metrics: (domain: string, window: ObservabilitySpan) =>
    [...observabilityKeys.all, 'metrics', domain, window] as const,
  queues: () => [...observabilityKeys.all, 'queues'] as const,
  dlq: ['platform', 'observability', 'dlq'] as const,
  dlqGroups: (filters: Record<string, string | undefined>) =>
    [...observabilityKeys.dlq, 'groups', filters] as const,
  dlqEvents: (filters: Record<string, string | undefined>) =>
    [...observabilityKeys.dlq, 'events', filters] as const,
  dlqGroupEvents: (groupId: string, filters: Record<string, string | undefined>) =>
    [...observabilityKeys.dlq, 'group-events', groupId, filters] as const,
  dlqEvent: (eventId: string) => [...observabilityKeys.dlq, 'event', eventId] as const,
};

function query(params: Record<string, string | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value) search.set(key, value);
  }
  const encoded = search.toString();
  return encoded ? `?${encoded}` : '';
}

// Health reads

/** The primary view: bands per domain per bucket, plus deploy and alarm markers. */
export function useTimeline(window: ObservabilitySpan) {
  return useQuery({
    queryKey: observabilityKeys.timeline(window),
    queryFn: () =>
      api
        .get<ApiResponse<TimelineResponse>>(`${BASE}/timeline${query(spanQuery(window))}`)
        .then((response) => response.data),
    staleTime: STALE_MS,
  });
}

/**
 * Deploy and alarm markers for the window, fetched alongside — not inside — the timeline.
 *
 * A separate request because the two reads have incompatible latency profiles. Bands
 * come from one batched CloudWatch call; markers come from a per-stack walk of
 * CloudFormation event history, an API that throttles account-wide and was measured
 * stalling 2.5-3.7s on individual stacks. Bundled together, the slow read set the floor
 * for the fast one and the bands waited on annotations.
 *
 * The chart renders as soon as the bands arrive and overlays markers when this
 * resolves. Alignment is preserved because both requests resolve the same `window`
 * server-side, so the markers land on the axis the bands drew.
 *
 * **Alarms and deploys are two requests**, merged here. Alarms are one sub-second
 * CloudWatch call; deploys walk each changed stack's CloudFormation history. Fetched
 * together the alarms — the markers an operator is looking for — waited ~10 seconds
 * behind the deploys on a busy day. Now each kind is drawn as soon as it lands.
 *
 * A longer `staleTime` than the rest: deploy and alarm history for a past window does
 * not change, and the server caches it for five minutes anyway.
 */
function useMarkerKind(window: ObservabilitySpan, kind: MarkerRequestKind, enabled: boolean) {
  return useQuery({
    queryKey: observabilityKeys.markers(window, kind),
    queryFn: () =>
      api
        .get<ApiResponse<MarkersResponse>>(
          `${BASE}/markers${query({ ...spanQuery(window), kind })}`
        )
        .then((response) => response.data),
    staleTime: 5 * 60_000,
    enabled,
  });
}

export function useTimelineMarkers(window: ObservabilitySpan, options: { enabled?: boolean } = {}) {
  // Gateable because the deploy read is genuinely expensive — a throttled, per-stack
  // CloudFormation history walk — so a surface that only *sometimes* draws markers
  // must be able to not pay for them. Defaults to enabled.
  const enabled = options.enabled ?? true;
  const alarms = useMarkerKind(window, 'alarm', enabled);
  const deploys = useMarkerKind(window, 'deploy', enabled);

  const data = useMemo<MarkersResponse | undefined>(() => {
    if (!alarms.data && !deploys.data) return undefined;
    const markers = [...(alarms.data?.markers ?? []), ...(deploys.data?.markers ?? [])].sort(
      (a, b) => a.at.localeCompare(b.at)
    );
    return {
      window,
      markers,
      observedAt: alarms.data?.observedAt ?? deploys.data?.observedAt ?? '',
    };
  }, [alarms.data, deploys.data, window]);

  return {
    data,
    // Loading until both land; each kind still renders the moment it arrives.
    isLoading: alarms.isLoading || deploys.isLoading,
    isError: alarms.isError && deploys.isError,
  };
}

/** Current band per domain with the issues that produced it. */
export function useCurrentHealth(window: ObservabilitySpan) {
  return useQuery({
    queryKey: observabilityKeys.health(window),
    queryFn: () =>
      api
        .get<ApiResponse<CurrentHealthResponse>>(`${BASE}/health${query(spanQuery(window))}`)
        .then((response) => response.data),
    staleTime: STALE_MS,
  });
}

/** One domain's signals, queues, issues and series. */
export function useDomainHealth(domain: string, window: ObservabilitySpan) {
  return useQuery({
    queryKey: observabilityKeys.domain(domain, window),
    queryFn: () =>
      api
        .get<ApiResponse<DomainHealthResponse>>(
          `${BASE}/health/${encodeURIComponent(domain)}${query(spanQuery(window))}`
        )
        .then((response) => response.data),
    enabled: !!domain,
    staleTime: STALE_MS,
  });
}

/** Chart series for the supporting panels. Omit `domain` for the edge API series. */
export function useObservabilityMetrics(domain: string, window: ObservabilitySpan) {
  return useQuery({
    queryKey: observabilityKeys.metrics(domain, window),
    queryFn: () =>
      api
        .get<ApiResponse<MetricsResponse>>(
          `${BASE}/metrics${query({ ...spanQuery(window), domain })}`
        )
        .then((response) => response.data),
    staleTime: STALE_MS,
  });
}

/**
 * Per-function and per-queue *time series* for one domain — the service page.
 *
 * Its own endpoint, not a projection of the timeline compose: the platform sweep
 * aggregates each domain into four SEARCH expressions to stay under CloudWatch's
 * 100-SEARCH cap, and per-function series are only affordable when scoped to a
 * single domain. Fetched on mount and window change like the rest of the surface,
 * behind the same 30-second staleness the server caches to.
 */
export function useServiceDetail(domain: string, window: ObservabilitySpan) {
  return useQuery({
    queryKey: observabilityKeys.service(domain, window),
    queryFn: () =>
      api
        .get<ApiResponse<ServiceDetailResponse>>(
          `${BASE}/service/${encodeURIComponent(domain)}${query(spanQuery(window))}`
        )
        .then((response) => response.data),
    enabled: !!domain,
    staleTime: STALE_MS,
  });
}

/** Every managed queue and dead-letter queue with live depth and oldest age. */
export function useManagedQueues() {
  return useQuery({
    queryKey: observabilityKeys.queues(),
    queryFn: () =>
      api.get<ApiResponse<QueuesResponse>>(`${BASE}/queues`).then((response) => response.data),
    staleTime: STALE_MS,
  });
}

/**
 * Refresh everything on the observability surface.
 *
 * One invalidation of the whole namespace rather than per-query refreshes: the
 * panels are all views of the same moment, and refreshing them individually would
 * leave the timeline and the summary describing different instants.
 */
export function useRefreshObservability() {
  const queryClient = useQueryClient();
  return () => queryClient.invalidateQueries({ queryKey: observabilityKeys.all });
}

// Self-test

/**
 * Run a domain's deep dependency check.
 *
 * A mutation rather than a query because it has a real cost per invocation and must
 * never fire on render. It is the only way to tell an idle domain from a broken
 * deploy: a Lambda with zero invocations and zero errors is invisible to CloudWatch.
 */
export function useRunSelfTest() {
  return useMutation<SelfTestResponse, Error, { domain: string }>({
    mutationFn: ({ domain }) =>
      api
        .post<ApiResponse<SelfTestResponse>>(
          `${BASE}/selftest/${encodeURIComponent(domain)}`,
          undefined
        )
        .then((response) => response.data),
    onError: (error) => logger.error('[useRunSelfTest] Failed', { error }),
  });
}

// Failed-message inbox

/**
 * Collapsed failure groups — the inbox's default view.
 *
 * Forty-four `ASSET_NOT_FOUND` failures from one bad batch is one problem. An inbox
 * that leads with items shows it as forty-four rows and gets abandoned.
 */
export function useDlqGroups(filters: Record<string, string | undefined> = {}) {
  return useQuery({
    queryKey: observabilityKeys.dlqGroups(filters),
    // `data.groups`, not `data.items`. This endpoint returns a named envelope with a
    // whole-scope total and a cap flag rather than a generic item list. Reading
    // `.items` yielded `undefined`, which is not an error — it is an empty inbox, so
    // every operator saw "no failed messages" while hundreds sat in the store and
    // nothing anywhere failed. Hence `test-dlq-inbox.test.tsx`, which asserts against
    // a captured real response body.
    queryFn: () =>
      api
        .get<ApiResponse<DlqGroupsResponse>>(`${BASE}/dlq/groups${query(filters)}`)
        .then((response) => response.data),
    staleTime: STALE_MS,
  });
}

/**
 * Items, optionally narrowed to one group or domain, cursor-paginated.
 *
 * The whole page is returned rather than just `items`: the server's `nextCursor` is
 * the only way to reach past the first page, and discarding it meant a group showing
 * "44" listed the first fifty and silently stopped with no control to go further.
 */
export function useDlqEvents(
  filters: Record<string, string | undefined> = {},
  options: { enabled?: boolean } = {}
) {
  return useQuery({
    queryKey: observabilityKeys.dlqEvents(filters),
    queryFn: () =>
      api
        .get<ApiListResponse<DlqEvent>>(`${BASE}/dlq/events${query(filters)}`)
        .then((response) => response.data),
    staleTime: STALE_MS,
    // Absent, every collapsed group row issued an unfiltered events query on mount —
    // the opposite of what collapsing them is for.
    enabled: options.enabled ?? true,
  });
}

/**
 * The members of one collapsed group, as an infinite query.
 *
 * An infinite query rather than a hand-rolled page accumulator, and the difference
 * is not style. The previous accumulator froze earlier pages in component state, so
 * a replay or discard — which invalidates the inbox namespace — refetched only the
 * page under the active cursor: rows already accumulated kept their stale statuses,
 * and a later page fetched against the now-changed dataset could repeat an item an
 * earlier page already showed (duplicate React keys included). `useInfiniteQuery`
 * owns every loaded page, so one invalidation refetches all of them in order, and a
 * failed "load more" keeps the pages already shown instead of wiping them.
 */
export function useDlqGroupEvents(
  groupId: string,
  filters: Record<string, string | undefined> = {},
  options: { enabled?: boolean } = {}
) {
  return useInfiniteQuery({
    queryKey: observabilityKeys.dlqGroupEvents(groupId, filters),
    queryFn: ({ pageParam }) =>
      api
        .get<ApiListResponse<DlqEvent>>(
          `${BASE}/dlq/events${query({ ...filters, groupId, cursor: pageParam || undefined })}`
        )
        .then((response) => response.data),
    initialPageParam: '',
    getNextPageParam: (lastPage) => lastPage.pagination.nextCursor ?? undefined,
    staleTime: STALE_MS,
    // Gated to expansion, like `useDlqEvents`: a collapsed row must not fetch.
    enabled: options.enabled ?? true,
  });
}

/** Detail including the original payload. Only fetched when explicitly opened. */
export function useDlqEvent(eventId: string | null) {
  return useQuery({
    queryKey: observabilityKeys.dlqEvent(eventId ?? ''),
    queryFn: () =>
      api
        .get<ApiResponse<DlqEvent>>(`${BASE}/dlq/events/${encodeURIComponent(eventId ?? '')}`)
        .then((response) => response.data),
    enabled: !!eventId,
  });
}

/**
 * Invalidate every inbox query.
 *
 * Shared by all four mutations below. A replay transitions an item to `replaying`
 * and a discard to `discarded`, both of which change group counts as well as item
 * rows, so narrowing the invalidation would leave a stale count next to a fresh row.
 */
function useInvalidateInbox() {
  const queryClient = useQueryClient();
  return () => queryClient.invalidateQueries({ queryKey: observabilityKeys.dlq });
}

/** Replay one stored payload back onto its recorded queue. */
export function useReplayDlqEvent() {
  const invalidate = useInvalidateInbox();
  return useMutation<{ replayId?: string }, Error, { eventId: string }>({
    mutationFn: ({ eventId }) =>
      api
        .post<ApiResponse<{ replayId?: string }>>(
          `${BASE}/dlq/events/${encodeURIComponent(eventId)}/replay`,
          undefined
        )
        .then((response) => response.data),
    onSuccess: invalidate,
    onError: (error) => logger.error('[useReplayDlqEvent] Failed', { error }),
  });
}

/** Replay with an edited body — the high-value case for a batch that failed on one bad field. */
export function useReplayModifiedDlqEvent() {
  const invalidate = useInvalidateInbox();
  return useMutation<{ replayId?: string }, Error, { eventId: string; body: string }>({
    mutationFn: ({ eventId, body }) =>
      api
        .post<ApiResponse<{ replayId?: string }>>(
          `${BASE}/dlq/events/${encodeURIComponent(eventId)}/replay-modified`,
          { body }
        )
        .then((response) => response.data),
    onSuccess: invalidate,
    onError: (error) => logger.error('[useReplayModifiedDlqEvent] Failed', { error }),
  });
}

/** Discard one item. A reason is required and audited — this destroys evidence. */
export function useDiscardDlqEvent() {
  const invalidate = useInvalidateInbox();
  return useMutation<{ status?: string }, Error, { eventId: string; reason: string }>({
    mutationFn: ({ eventId, reason }) =>
      api
        .post<ApiResponse<{ status?: string }>>(
          `${BASE}/dlq/events/${encodeURIComponent(eventId)}/discard`,
          { reason }
        )
        .then((response) => response.data),
    onSuccess: invalidate,
    onError: (error) => logger.error('[useDiscardDlqEvent] Failed', { error }),
  });
}

/**
 * Replay or discard a whole group, capped server-side.
 *
 * Two separate paths rather than one endpoint taking a verb, because the edge
 * authorizer cannot read a request body: a combined endpoint could only map to one
 * scope, so it would either let a replay-holder bulk-discard or block a
 * discard-holder from doing so.
 */
export function useDlqGroupAction() {
  const invalidate = useInvalidateInbox();
  return useMutation<
    DlqGroupActionResponse,
    Error,
    { groupId: string; action: 'replay' | 'discard'; reason?: string; tenantId?: string }
  >({
    // `tenantId` narrows the action to one tenant's members of the group — the same
    // population the row counted under that filter. Absent, the group spans tenants.
    mutationFn: ({ groupId, action, reason, tenantId }) =>
      api
        .post<ApiResponse<DlqGroupActionResponse>>(
          `${BASE}/dlq/groups/${encodeURIComponent(groupId)}/${action}${query({ tenantId })}`,
          { reason }
        )
        .then((response) => response.data),
    onSuccess: invalidate,
    onError: (error) => logger.error('[useDlqGroupAction] Failed', { error }),
  });
}

/**
 * Eligibility counts for a group action, without performing it.
 *
 * Separate from {@link useDlqGroupAction} rather than a flag on it, for two reasons.
 * The dry run returns a different shape — counts, not per-item outcomes — so one
 * mutation typed for both would have to union them and every caller would narrow.
 * And `dryRun` travels differently per verb: replay reads it from the query string
 * (the edge authorizer maps a URL to a scope and cannot read a body), discard from
 * the body. Sending it in the body for both, as this previously did, meant a dry-run
 * *replay* silently executed for real. It is set in both places here so the caller
 * cannot get it wrong, and neither can a future verb.
 *
 * A dry run mutates nothing, so it deliberately does not invalidate the cache.
 */
export function useDlqGroupDryRun() {
  return useMutation<
    DlqGroupDryRunResponse,
    Error,
    { groupId: string; action: 'replay' | 'discard'; reason?: string; tenantId?: string }
  >({
    mutationFn: ({ groupId, action, reason, tenantId }) =>
      api
        .post<ApiResponse<DlqGroupDryRunResponse>>(
          `${BASE}/dlq/groups/${encodeURIComponent(groupId)}/${action}${query({ dryRun: 'true', tenantId })}`,
          {
            // Discard validates its body, so the reason has to satisfy the model even
            // for a dry run that will never record it.
            reason: reason && reason.length > 0 ? reason : 'dry run',
            dryRun: true,
          }
        )
        .then((response) => response.data),
    onError: (error) => logger.error('[useDlqGroupDryRun] Failed', { error }),
  });
}
