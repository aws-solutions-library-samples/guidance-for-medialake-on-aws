/**
 * EventBridge adapter for publishing domain events.
 *
 * Fire-and-forget: logs failures but does not throw, so callers
 * are never blocked by event publishing errors.
 *
 * Auto-injects `source: 'media-lake.models'` and `schemaVersion: '1.0'`
 * into every event detail.
 *
 */

import {
    EventBridgeClient,
    PutEventsCommand,
    type PutEventsCommandOutput,
    type PutEventsRequestEntry,
} from '@aws-sdk/client-eventbridge';
import {
    EventBridgeV2Client,
    PutEventsCommand as PutEventsV2Command,
} from '@aws-sdk/client-eventbridgev2';
import { Logger } from '@aws-lambda-powertools/logger';
import type { ModelServiceEvent } from '../domain/events.js';
import { EVENT_SOURCE, SCHEMA_VERSION } from '../domain/events.js';
import { toV2Entry, v2BusArn } from './event-groups.js';

const logger = new Logger({ serviceName: 'models-event-publisher' });
const client = new EventBridgeClient({});
const EVENT_BUS_NAME = process.env.EVENT_BUS_NAME ?? '';
/**
 * EventsV2 bus ARN (`EVENT_BUS_ARN`, injected by LambdaFactory where the Region
 * offers EventsV2). When set every publish goes there, with an event group and a
 * dedup key per entry (./event-groups.ts); the V2 → classic bridge carries it on to
 * the classic bus. When unset the classic path below runs unchanged.
 */
const EVENT_BUS_ARN = v2BusArn();
const v2Client = EVENT_BUS_ARN ? new EventBridgeV2Client({}) : undefined;

/** Max entries per PutEvents API call: 10 on classic, 100 on EventsV2. */
const MAX_BATCH_SIZE = EVENT_BUS_ARN ? 100 : 10;

/**
 * Build a PutEvents entry from a domain event.
 *
 * The domain events are camelCase, but the platform event-detail contract is a
 * snake_case `tenant_id` — the audit worker partitions on it and dead-letters an
 * event without one, and every Python consumer reads it. So the detail carries
 * both: `tenantId` for the existing camelCase readers, `tenant_id` for the
 * contract. An event that already sets `tenant_id` (ModelJobCompleted) keeps it.
 */
function toEntry(event: ModelServiceEvent): PutEventsRequestEntry {
    const { source: _source, detailType, ...rest } = event;
    return {
        Source: EVENT_SOURCE,
        DetailType: detailType,
        EventBusName: EVENT_BUS_NAME,
        Detail: JSON.stringify({
            tenant_id: rest.tenantId,
            ...rest,
            schemaVersion: SCHEMA_VERSION,
        }),
    };
}

/**
 * Log every entry EventBridge rejected inside an otherwise successful call.
 *
 * `PutEvents` answers 200 with `FailedEntryCount > 0` when it drops some
 * entries (throttled, too large, a bad bus), and the SDK does not throw for
 * that. Treating the call as success meant a rejected `ModelInvoked` — the
 * billing fact the cost aggregator and the Prompt Service's usage ingest both
 * read — disappeared without a trace. Still fire-and-forget: the invocation
 * record was already written, so the caller is not failed; the loss is named.
 */
function logRejectedEntries(
    response: PutEventsCommandOutput,
    entries: PutEventsRequestEntry[],
    context: Record<string, unknown>,
): void {
    if (!response.FailedEntryCount) return;
    const rejected = (response.Entries ?? []).flatMap((result, index) =>
        result.ErrorCode
            ? [
                  {
                      detailType: entries[index]?.DetailType,
                      errorCode: result.ErrorCode,
                      errorMessage: result.ErrorMessage,
                      detailBytes: Buffer.byteLength(entries[index]?.Detail ?? '', 'utf8'),
                  },
              ]
            : [],
    );
    logger.error('EventBridge rejected event entries', {
        ...context,
        failedEntryCount: response.FailedEntryCount,
        rejected,
    });
}

/**
 * Send one batch on the selected transport. EventsV2 answers per entry with a
 * `SuccessCode` (`PUBLISHED` | `DEDUPLICATED` — both successes) or an `ErrorCode`;
 * its response is normalised to the classic shape so one rejection logger serves
 * both.
 */
async function send(entries: PutEventsRequestEntry[]): Promise<PutEventsCommandOutput> {
    if (v2Client) {
        const response = await v2Client.send(
            new PutEventsV2Command({ EventBusArn: EVENT_BUS_ARN, Entries: entries.map(toV2Entry) }),
        );
        const results = response.Entries ?? [];
        return {
            $metadata: response.$metadata,
            FailedEntryCount: results.filter((r) => r.ErrorCode).length,
            Entries: results.map((r) => ({
                EventId: r.EventId,
                ErrorCode: r.ErrorCode,
                ErrorMessage: r.ErrorMessage,
            })),
        };
    }
    return client.send(new PutEventsCommand({ Entries: entries }));
}

/**
 * Publish a single domain event to EventBridge.
 * Errors are logged but not thrown (fire-and-forget).
 */
export async function publishEvent(event: ModelServiceEvent): Promise<void> {
    const entry = toEntry(event);
    try {
        const response = await send([entry]);
        logRejectedEntries(response, [entry], { detailType: event.detailType });
    } catch (error) {
        logger.error('Failed to publish event', {
            detailType: event.detailType,
            error: error instanceof Error ? error.message : String(error),
        });
    }
}

/**
 * Publish multiple domain events to EventBridge.
 * Batches into groups of 10 (EventBridge PutEvents limit).
 * Errors are logged but not thrown (fire-and-forget).
 */
export async function publishEvents(events: ModelServiceEvent[]): Promise<void> {
    if (events.length === 0) return;

    const entries = events.map(toEntry);

    for (let i = 0; i < entries.length; i += MAX_BATCH_SIZE) {
        const batch = entries.slice(i, i + MAX_BATCH_SIZE);
        try {
            const response = await send(batch);
            logRejectedEntries(response, batch, {
                batchIndex: i / MAX_BATCH_SIZE,
                batchSize: batch.length,
            });
        } catch (error) {
            logger.error('Failed to publish event batch', {
                batchIndex: i / MAX_BATCH_SIZE,
                batchSize: batch.length,
                error: error instanceof Error ? error.message : String(error),
            });
        }
    }
}
