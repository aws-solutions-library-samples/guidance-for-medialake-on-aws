/**
 * Compiled-prompt snapshot — what an invocation actually sent, kept for audit.
 *
 * A reader asking "what produced this metadata value?" can already be told which
 * prompt, which version and which model. That is not the same as being able to
 * read the prompt: an alias moves, a version's slots are filled from the asset at
 * run time, and a `redact` PII policy can remove some of them. Recompiling the
 * version later answers "what does v1 compile to now", not "what was sent then".
 *
 * So this takes the IR the invocation is about to hand the provider and reduces it
 * to a durable snapshot:
 *
 * - **Post-redaction.** The IR arrives after the Prompt Service applied PII
 *   policy, so a redacted slot's value was already removed before it reached here.
 *   `redactedSlots` names them, mirroring the compile result.
 * - **No credentials.** A part's `mediaUrl` is frequently presigned, and a
 *   presigned URL IS an access grant. The query string is dropped so the snapshot
 *   records WHICH object was sent without carrying a key to fetch it.
 * - **Bounded.** DynamoDB items cap at 400KB and this rides on an execution
 *   record next to usage figures, so oversized text is truncated with a marker
 *   rather than failing the write — a snapshot that loses the tail is worth more
 *   than an execution record that never persists.
 * - **Verifiable.** `hash` is taken over the FULL canonical snapshot before
 *   truncation, so a truncated snapshot still proves which prompt text ran.
 *
 * Pure by design (no clients, no clock): the invocation path calls it, the tests
 * drive it directly.
 *
 */

import { createHash } from 'node:crypto';
import type { IntermediateRepresentation } from './prompt-ir';

/** Total characters of serialized snapshot text kept on the record. */
export const SNAPSHOT_TEXT_BUDGET = 60_000;

/** Marker appended to a part whose text was cut. */
export const TRUNCATION_MARKER = '…[truncated]';

/** One part of a snapshot message. Mirrors `IrPart`, minus the schema payload. */
export interface SnapshotPart {
    type: string;
    text?: string;
    /** Object identity only — any query string (a presigned grant) is dropped. */
    mediaUrl?: string;
    mediaType?: string;
    entityName?: string;
}

export interface SnapshotMessage {
    role: string;
    parts: SnapshotPart[];
}

/**
 * One Pegasus segment definition as sent. Under `segment_definition_array` these ARE
 * the request — the rendered messages are not sent at all — so a snapshot of the
 * messages alone showed a one-line task note and none of what the model was asked.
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
    /** True when any part's text was cut to fit the budget. */
    truncated: boolean;
    /** sha256 over the canonical, UNtruncated snapshot. */
    hash: string;
}

/**
 * Strip a URL's query string, keeping enough to identify the object.
 *
 * Presigned URLs carry `X-Amz-Signature` and friends; storing them would leave a
 * usable credential in an audit record that outlives the request.
 */
export function stripUrlCredentials(url: string): string {
    const cut = url.indexOf('?');
    return cut === -1 ? url : url.slice(0, cut);
}

function toSnapshotParts(parts: readonly Record<string, unknown>[]): SnapshotPart[] {
    return parts.map((part) => {
        const out: SnapshotPart = { type: String(part.type ?? 'text') };
        if (typeof part.text === 'string') out.text = part.text;
        if (typeof part.mediaUrl === 'string') out.mediaUrl = stripUrlCredentials(part.mediaUrl);
        if (typeof part.mediaType === 'string') out.mediaType = part.mediaType;
        if (typeof part.entityName === 'string') out.entityName = part.entityName;
        return out;
    });
}

/** Total characters of `text` across every part. */
function textLength(messages: readonly SnapshotMessage[]): number {
    let total = 0;
    for (const message of messages) {
        for (const part of message.parts) total += part.text?.length ?? 0;
    }
    return total;
}

/**
 * Cut part texts, in order, until the total fits the budget.
 *
 * Earlier parts are kept whole and later ones absorb the loss: a prompt's system
 * message and instructions come first, so a reader keeps the part that explains
 * what the model was asked to do.
 */
function truncateToBudget(messages: SnapshotMessage[], budget: number): boolean {
    let remaining = budget;
    let truncated = false;
    for (const message of messages) {
        for (const part of message.parts) {
            if (part.text === undefined) continue;
            if (part.text.length <= remaining) {
                remaining -= part.text.length;
                continue;
            }
            part.text = part.text.slice(0, Math.max(0, remaining)) + TRUNCATION_MARKER;
            remaining = 0;
            truncated = true;
        }
    }
    return truncated;
}

/**
 * Reduce a compiled IR to the snapshot stored on the execution record.
 *
 * @param ir The rendered prompt, already post-redaction.
 * @param budget Characters of prompt text to keep (tests override it).
 */
export function snapshotCompiledPrompt(
    ir: IntermediateRepresentation,
    budget: number = SNAPSHOT_TEXT_BUDGET,
    segmentDefinitions?: readonly { name: string; prompt?: string; fields?: Record<string, unknown> }[],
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

    // Hash the full snapshot BEFORE truncating, so the digest identifies the
    // prompt that ran even when the stored copy is clipped. The definitions are
    // hashed only when present, so a message-only snapshot keeps its old digest.
    const hashed = definitions
        ? { messages, segmentDefinitions: definitions, estimatedTokens: ir.estimatedTokens ?? 0 }
        : { messages, estimatedTokens: ir.estimatedTokens ?? 0 };
    const hash = createHash('sha256').update(JSON.stringify(hashed)).digest('hex');

    let truncated = textLength(messages) > budget ? truncateToBudget(messages, budget) : false;
    if (definitions) {
        const remaining = Math.max(0, budget - textLength(messages));
        truncated = truncateDefinitions(definitions, remaining) || truncated;
    }

    return {
        messages,
        ...(definitions ? { segmentDefinitions: definitions } : {}),
        estimatedTokens: ir.estimatedTokens ?? 0,
        truncated,
        hash,
    };
}

/**
 * Fit the definitions' prose (each definition prompt, then its field descriptions)
 * into `budget` characters in order, as message text is fitted: earlier text whole,
 * later text cut with the marker. Field names, types and vocabularies are never cut —
 * they are the shape the answer had to take.
 */
function truncateDefinitions(definitions: SnapshotSegmentDefinition[], budget: number): boolean {
    let remaining = budget;
    let truncated = false;
    const fit = (text: string): string => {
        if (text.length <= remaining) {
            remaining -= text.length;
            return text;
        }
        truncated = true;
        const cut = text.slice(0, Math.max(0, remaining)) + TRUNCATION_MARKER;
        remaining = 0;
        return cut;
    };
    for (const definition of definitions) {
        definition.prompt = fit(definition.prompt);
        for (const spec of Object.values(definition.fields)) {
            if (spec && typeof spec === 'object') {
                const record = spec as Record<string, unknown>;
                if (typeof record.description === 'string') record.description = fit(record.description);
            }
        }
    }
    return truncated;
}
