/**
 * Async invoker for the catalog-sync worker Lambda.
 *
 * The manual-sync route hands the ACTUAL work to the catalog-sync Lambda
 * (fire-and-forget `Event` invocation) instead of running discovery inline:
 * a full Bedrock/fal catalog sync takes longer than the API Lambda's 35s
 * budget, and the worker already owns the sync logic, retries, and events.
 *
 * The payload mimics an EventBridge envelope (`detail-type` +`detail`) so the
 * worker's existing event dispatch handles it without a second entry point.
 */

import { InvokeCommand, LambdaClient } from '@aws-sdk/client-lambda';

let _client: LambdaClient | null = null;

function getClient(): LambdaClient {
    if (!_client) {
        _client = new LambdaClient({});
    }
    return _client;
}

/** Reset the client singleton (for testing). @internal */
export function _resetLambdaClient(): void {
    _client = null;
}

/**
 * Fire an async ManualSyncRequested invocation of the catalog-sync worker.
 *
 * @throws when CATALOG_SYNC_FUNCTION_NAME is not configured or the invoke
 *         is rejected (caller maps to a 5xx — the sync did not start).
 */
export async function requestManualSync(tenantId: string, providerId: string): Promise<void> {
    const functionName = process.env.CATALOG_SYNC_FUNCTION_NAME;
    if (!functionName) {
        throw new Error('CATALOG_SYNC_FUNCTION_NAME environment variable is not set');
    }

    await getClient().send(
        new InvokeCommand({
            FunctionName: functionName,
            InvocationType: 'Event',
            Payload: new TextEncoder().encode(
                JSON.stringify({
                    'detail-type': 'ManualSyncRequested',
                    detail: { tenantId, providerId },
                }),
            ),
        }),
    );
}
