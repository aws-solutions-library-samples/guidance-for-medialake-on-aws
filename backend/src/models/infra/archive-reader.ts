/**
 * `archive-reader` transport — invoke the cold-tier read Lambda directly.
 *
 * WHY THE ARCHIVE READ IS A LAMBDA RATHER THAN CODE HERE
 * -----------------------------------------------------
 * The validated path from a value to cold-tier SQL is Python:
 * `shared_utilities.cold_store` owns the identifier rule, the type allowlist and
 * `sql_string_literal` — including its measured proof that an Athena `?` is NOT a
 * bound value but substituted text evaluated as a SQL expression. Rebuilding that in
 * TypeScript would be a second copy of the reasoning that protects the history read,
 * and the second copy is the one that gets it wrong.
 *
 * Direct invocation rather than an HTTP hop, for the same reasons the ONNX
 * `internal-lambda` transport gives: no second auth scheme, no second timeout, and
 * `lambda:InvokeFunction` on one ARN is a narrower grant than an endpoint reachable
 * by anything holding a URL.
 *
 * The ARN comes from the environment, never from the request. A caller-supplied ARN
 * would turn this into an arbitrary-Lambda-invocation primitive holding the Models
 * Service's own role.
 */

import { LambdaClient, InvokeCommand } from '@aws-sdk/client-lambda';
import { Logger } from '@aws-lambda-powertools/logger';

const logger = new Logger({ serviceName: 'models-archive-reader' });

const lambda = new LambdaClient({});

/** Raised when the archive tier is not deployed in this environment. */
export class ArchiveReaderNotConfiguredError extends Error {
    constructor() {
        super('archive reader function is not configured');
        this.name = 'ArchiveReaderNotConfiguredError';
    }
}

/** Raised when the archive read failed for a reason the caller cannot fix. */
export class ArchiveReaderInvocationError extends Error {
    constructor(message: string) {
        super(message);
        this.name = 'ArchiveReaderInvocationError';
    }
}

export interface ArchiveQuery {
    tenantId: string;
    modelId?: string;
    status?: string;
    since?: string;
    until?: string;
    limit?: number;
}

export interface ArchiveResult {
    items: Record<string, unknown>[];
    searchedTier: 'archive';
    nextCursor: null;
}

/**
 * Query the Iceberg export for invocations older than the fast tier's window.
 *
 * Returns the reader's payload unchanged, including its `searchedTier`: the API's
 * contract is that every response says which tier answered, and re-deriving that here
 * would be a second place for the two to disagree.
 */
export async function readArchive(query: ArchiveQuery): Promise<ArchiveResult> {
    const functionName = process.env.INVOCATIONS_ARCHIVE_READER_FUNCTION;
    if (!functionName) {
        // A distinct error rather than an empty result: the route turns this into an
        // honest "this environment has no archive tier", where an empty page would
        // claim the history does not exist.
        throw new ArchiveReaderNotConfiguredError();
    }

    const response = await lambda.send(
        new InvokeCommand({
            FunctionName: functionName,
            // RequestResponse: the caller is waiting on the rows. An archive read
            // takes seconds, which is why it is a deliberate second request from the
            // client rather than part of the default page load.
            InvocationType: 'RequestResponse',
            Payload: Buffer.from(JSON.stringify(query)),
        }),
    );

    if (response.FunctionError) {
        const detail = response.Payload
            ? Buffer.from(response.Payload).toString('utf8')
            : 'no payload';
        logger.error('Archive reader reported an error', { detail });
        // Surfaced rather than degraded to an empty page: the route uses "no rows"
        // to mean "nothing was ever recorded", so a failure reported as empty would
        // be a wrong answer rather than a missing one.
        throw new ArchiveReaderInvocationError(`archive read failed: ${detail}`);
    }

    if (!response.Payload) {
        throw new ArchiveReaderInvocationError('archive reader returned no payload');
    }

    return JSON.parse(Buffer.from(response.Payload).toString('utf8')) as ArchiveResult;
}

/**
 * Whether an archive query can actually be ANSWERED in this environment.
 *
 * Gated on the reader function being configured rather than on the export existing: the
 * archiver writes the export as invocations happen, so it is there long before anything
 * can query it. Reporting availability from the export alone would have the UI offer a
 * deeper search that returns an error.
 */
export function archiveReaderConfigured(): boolean {
    return Boolean(process.env.INVOCATIONS_ARCHIVE_READER_FUNCTION);
}
