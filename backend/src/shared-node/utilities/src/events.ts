/**
 * Domain event publishing helpers for Media Lake Node.js Lambda functions.
 *
 * Mirrors the Python shared_utilities.events module — same fire-and-forget
 * pattern, same envelope metadata, same EventBridge integration.
 *
 * Usage:
 *   import { publishEvent } from '@medialake/utilities';
 *
 *   await publishEvent({
 *     source: 'media-lake.models',
 *     detailType: 'ModelCreated',
 *     modelId: 'model-123',
 *     tenantId: 'tenant-456',
 *   });
 */

import { getCurrentContext } from './request-context.js';

export interface DomainEvent {
    /** EventBridge source, e.g. 'media-lake.models' */
    source: string;
    /** EventBridge detail type, e.g. 'ModelCreated' */
    detailType: string;
    /** Additional event payload fields */
    [key: string]: unknown;
}

/** sha256 hex via Web Crypto (the same global `crypto` this module uses for UUIDs). */
async function sha256Hex(text: string): Promise<string> {
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
    return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');
}

/**
 * Publish a domain event to EventBridge.
 *
 * Reads EVENT_BUS_NAME from environment. Failures are logged but never
 * thrown — event publishing must not break the request path.
 *
 * EventsV2: when `EVENT_BUS_ARN` names a V2 bus (LambdaFactory injects it where
 * the Region offers EventsV2), the event goes there with an `EventGroupId` and a
 * `DeduplicationId`, the same rules as Python `shared_utilities.event_groups`:
 * grouped by `options.groupBy` (a detail field) when given, else a group of one;
 * deduplicated on sha256(`source|detailType|eventId`). A non-V2 `options.eventBusName`
 * keeps the classic transport. `@aws-sdk/client-eventbridgev2` is imported lazily,
 * like the classic client.
 *
 * @returns The generated event ID on success, or null if suppressed/failed.
 */
export async function publishEvent(
    event: DomainEvent,
    options?: { eventBusName?: string; groupBy?: string },
): Promise<string | null> {
    const busName =
        options?.eventBusName ?? process.env.EVENT_BUS_NAME ?? '';
    const envArn = process.env.EVENT_BUS_ARN ?? '';
    const named = options?.eventBusName;
    const v2Arn = named?.includes(':event-busv2/')
        ? named
        : envArn.includes(':event-busv2/') && (!named || named === process.env.EVENT_BUS_NAME)
          ? envArn
          : '';
    if (!busName && !v2Arn) return null;

    const eventId = crypto.randomUUID();
    const timestamp = new Date().toISOString().replace('+00:00', 'Z');

    // Build detail from event fields, excluding routing fields
    const { source, detailType, ...rest } = event;
    const detail: Record<string, unknown> = { ...rest };

    // Inject envelope metadata from request context
    const ctx = getCurrentContext();
    detail.eventId = eventId;
    detail.timestamp = timestamp;
    if (ctx.tenantId && !('tenantId' in detail)) {
        detail.tenantId = ctx.tenantId;
    }
    if (ctx.correlationId) {
        detail.correlationId = ctx.correlationId;
    }
    if (ctx.userId) {
        detail.performedBy = ctx.userId;
    }

    if (v2Arn) {
        try {
            const { EventBridgeV2Client, PutEventsCommand } = await import(
                '@aws-sdk/client-eventbridgev2'
            );
            const tenant = String(detail.tenantId ?? detail.tenant_id ?? '_');
            const groupValue = options?.groupBy ? detail[options.groupBy] : undefined;
            const group = (
                groupValue !== undefined && groupValue !== null && groupValue !== ''
                    ? `${tenant}:${options!.groupBy!.replace(/Id$/, '')}:${String(groupValue)}`
                    : `${tenant}:event:${eventId}`
            ).slice(0, 128);
            const response = await new EventBridgeV2Client({}).send(
                new PutEventsCommand({
                    EventBusArn: v2Arn,
                    Entries: [
                        {
                            Source: source,
                            DetailType: detailType,
                            Detail: JSON.stringify(detail),
                            SystemMetadata: {
                                EventGroupId: group,
                                DeduplicationId: await sha256Hex(
                                    `${source}|${detailType}|${eventId}`,
                                ),
                            },
                        },
                    ],
                }),
            );
            return response.Entries?.[0]?.ErrorCode ? null : eventId;
        } catch {
            return null;
        }
    }

    try {
        // Dynamic import to avoid bundling @aws-sdk/client-eventbridge
        // when not used. The SDK is available at runtime in Lambda.
        const { EventBridgeClient, PutEventsCommand } = await import(
            '@aws-sdk/client-eventbridge'
        );
        const client = new EventBridgeClient({});
        await client.send(
            new PutEventsCommand({
                Entries: [
                    {
                        Source: source,
                        DetailType: detailType,
                        Detail: JSON.stringify(detail),
                        EventBusName: busName,
                    },
                ],
            }),
        );
        return eventId;
    } catch {
        // Swallow errors — event publishing must not break the request path
        return null;
    }
}
