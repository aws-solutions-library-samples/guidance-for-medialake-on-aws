/**
 * EventsV2 (Custom Event Bus) entries for Models Service events.
 *
 * Mirrors `shared_utilities.event_groups` in Python so a Models event lands in the
 * same kind of group as every other platform event:
 *
 * - `EventGroupId` = `{tenant}:{aggregate}:{id}` for the aggregate the event is
 *   about. Aggregates by detail type: invocations by `invocationId`, jobs by
 *   `jobId`, models by `modelId`, aliases by `aliasId`, providers by `providerId`,
 *   policies by `policyId`. Anything else is a group of one — telemetry never
 *   shares a group by accident.
 * - `DeduplicationId` = sha256(`source|detailType|eventId`), so an SDK retry is
 *   suppressed by the bus while a different event is never mistaken for it.
 *
 * Pure: no AWS SDK import, so the rules are unit-testable on their own.
 */

import { createHash, randomUUID } from 'node:crypto';

/** EventsV2 / SQS FIFO limit on the group id. */
export const MAX_GROUP_ID_LENGTH = 128;

/** Characters an SQS FIFO MessageGroupId accepts: alphanumerics and ASCII punctuation. */
const SAFE = /^[A-Za-z0-9!"#$%&'()*+,\-./:;<=>?@[\\\]^_`{|}~]+$/;

/** The detail field that names each Models event's aggregate, most specific first. */
const AGGREGATE_FIELDS: readonly string[] = [
    'invocationId',
    'jobId',
    'modelId',
    'aliasId',
    'providerId',
    'policyId',
];

/** The V2 bus ARN in `EVENT_BUS_ARN`, or `''` (classic transport). */
export function v2BusArn(env: NodeJS.ProcessEnv = process.env): string {
    const arn = env.EVENT_BUS_ARN ?? '';
    return arn.includes(':event-busv2/') ? arn : '';
}

function stem(field: string): string {
    return field.endsWith('Id') ? field.slice(0, -2) : field;
}

/** A bounded `{tenant}:{aggregate}:{value}` group id; long or unsafe keys are hashed. */
export function groupKey(tenant: string | undefined, aggregate: string, value: unknown): string {
    const t = tenant || '_';
    const s = stem(aggregate);
    const key = `${t}:${s}:${String(value)}`;
    if (key.length <= MAX_GROUP_ID_LENGTH && SAFE.test(key)) return key;
    const digest = createHash('sha256').update(key).digest('hex').slice(0, 40);
    const safeTenant = SAFE.test(t) && t.length <= 64 ? t : 'h';
    return `${safeTenant}:${s}:h:${digest}`.slice(0, MAX_GROUP_ID_LENGTH);
}

/** The EventGroupId for one Models event detail. */
export function resolveGroup(detail: Record<string, unknown>, eventId: string): string {
    const tenant = (detail.tenant_id ?? detail.tenantId) as string | undefined;
    for (const field of AGGREGATE_FIELDS) {
        const value = detail[field];
        if (value !== undefined && value !== null && value !== '' && typeof value !== 'object') {
            return groupKey(tenant, field, value);
        }
    }
    return groupKey(tenant, 'event', eventId);
}

/** sha256(`source|detailType|eventId`) as hex. */
export function deduplicationId(source: string, detailType: string, eventId: string): string {
    return createHash('sha256').update(`${source}|${detailType}|${eventId}`).digest('hex');
}

export interface V2Entry {
    Source: string;
    DetailType: string;
    Detail: string;
    SystemMetadata: { EventGroupId: string; DeduplicationId: string };
}

/**
 * Turn a classic-shaped entry into an EventsV2 one.
 *
 * The dedup unit is the detail's own `eventId`/`event_id`, else its `invocationId`
 * (stable per invocation, and the key is per detail type, so `ModelInvoked` and
 * `ModelInvocationFailed` of one invocation never collide), else a fresh UUID — a
 * one-off event is never deduplicated against another.
 */
export function toV2Entry(entry: { Source?: string; DetailType?: string; Detail?: string }): V2Entry {
    const source = entry.Source ?? '';
    const detailType = entry.DetailType ?? '';
    const detailJson = entry.Detail ?? '{}';
    const detail = JSON.parse(detailJson) as Record<string, unknown>;
    const eventId = String(
        detail.eventId ?? detail.event_id ?? detail.invocationId ?? randomUUID(),
    );
    return {
        Source: source,
        DetailType: detailType,
        Detail: detailJson,
        SystemMetadata: {
            EventGroupId: resolveGroup(detail, eventId),
            DeduplicationId: deduplicationId(source, detailType, eventId),
        },
    };
}
