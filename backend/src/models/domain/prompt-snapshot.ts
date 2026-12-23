/**
 * Compiled-prompt snapshot — what an invocation actually sent, kept for audit.
 *
 * A reader asking "what produced this metadata value?" can already be told which
 * prompt, which version and which model. That is not the same as being able to
 * read the prompt: a label moves, a version's variables are filled from the asset
 * at run time. Recompiling the version later answers "what does 1.2.0 compile to
 * now", not "what was sent then".
 *
 * So this takes the IR the invocation is about to hand the provider and reduces it
 * to a durable snapshot:
 *
 * - **Full.** Today's 60,000-character truncation is gone: the executions table
 *   stores a snapshot inline up to its item budget and offloads a bigger one to
 *   the runtime-data bucket's `prompts/` prefix (`payloadRef`), so nothing is cut.
 * - **No credentials.** A resolved media URL is frequently presigned, and a
 *   presigned URL IS an access grant. The query string is dropped so the snapshot
 *   records WHICH object was sent without carrying a key to fetch it. The asset
 *   reference itself is kept.
 * - **Verifiable.** `hash` is sha256 over the canonical snapshot.
 *
 * Pure by design (no clients, no clock).
 *
 */

import { createHash } from 'node:crypto';
import type { PegasusSegmentDefinition } from './prompt-ir';

/** One part of a snapshot message. */
export interface SnapshotPart {
    type: string;
    text?: string;
    cacheBoundary?: boolean;
    name?: string;
    purpose?: string;
    /** The asset reference as compiled (`assetId`, `accepts`) or the URL's identity. */
    assetId?: string;
    accepts?: string;
    /** Object identity only — any query string (a presigned grant) is dropped. */
    mediaUrl?: string;
    libraryCollectionId?: string;
    resourceId?: string;
}

export interface SnapshotMessage {
    role: string;
    parts: SnapshotPart[];
}

/**
 * One Pegasus segment definition as sent. Under `segment_definition_array` these ARE
 * the request — the rendered messages are not sent at all.
 */
export interface SnapshotSegmentDefinition {
    name: string;
    prompt: string;
    /** Field name → {type, description, enum?, items?}, in the order sent. */
    fields: Record<string, unknown>;
}

export interface CompiledPromptSnapshot {
    messages: SnapshotMessage[];
    /** Present when the request was the segment definitions, not the messages. */
    segmentDefinitions?: SnapshotSegmentDefinition[];
    estimatedTokens: number;
    /** sha256 over the canonical snapshot. */
    hash: string;
}

/** Strip a URL's query string, keeping enough to identify the object. */
export function stripUrlCredentials(url: string): string {
    const cut = url.indexOf('?');
    return cut === -1 ? url : url.slice(0, cut);
}

function toSnapshotParts(parts: readonly Record<string, unknown>[]): SnapshotPart[] {
    return parts.map((part) => {
        const out: SnapshotPart = { type: String(part.type ?? 'text') };
        if (typeof part.text === 'string') out.text = part.text;
        if (part.cacheBoundary === true) out.cacheBoundary = true;
        if (typeof part.name === 'string' && part.name) out.name = part.name;
        if (typeof part.purpose === 'string') out.purpose = part.purpose;
        const ref = part.ref as Record<string, unknown> | null | undefined;
        if (ref && typeof ref.assetId === 'string') out.assetId = ref.assetId;
        if (ref && typeof ref.accepts === 'string') out.accepts = ref.accepts;
        const url = typeof part.url === 'string' ? part.url : ref && typeof ref.url === 'string' ? ref.url : null;
        if (url) out.mediaUrl = stripUrlCredentials(url);
        const library = part.library as Record<string, unknown> | null | undefined;
        if (library && typeof library.collectionId === 'string') out.libraryCollectionId = library.collectionId;
        if (typeof part.resourceId === 'string' && part.resourceId) out.resourceId = part.resourceId;
        return out;
    });
}

/**
 * Reduce a compiled (and resolved) IR to the snapshot stored on the execution record.
 *
 * @param ir The prompt as sent: messages whose media parts may carry a resolved `url`.
 * @param estimatedTokens The compile result's token estimate.
 * @param segmentDefinitions The Pegasus definitions, when they were the request.
 */
export function snapshotCompiledPrompt(
    ir: { messages: readonly { role: string; parts: readonly unknown[] }[] },
    estimatedTokens: number,
    segmentDefinitions?: readonly PegasusSegmentDefinition[],
): CompiledPromptSnapshot {
    const messages: SnapshotMessage[] = (ir.messages ?? []).map((message) => ({
        role: String(message.role),
        parts: toSnapshotParts((message.parts ?? []) as unknown as Record<string, unknown>[]),
    }));

    const definitions: SnapshotSegmentDefinition[] | undefined = segmentDefinitions?.length
        ? segmentDefinitions.map((d) => ({
              name: d.name,
              prompt: d.prompt ?? '',
              fields: structuredClone(d.fields ?? {}),
          }))
        : undefined;

    const hashed = definitions
        ? { messages, segmentDefinitions: definitions, estimatedTokens }
        : { messages, estimatedTokens };
    const hash = createHash('sha256').update(JSON.stringify(hashed)).digest('hex');

    return {
        messages,
        ...(definitions ? { segmentDefinitions: definitions } : {}),
        estimatedTokens,
        hash,
    };
}
