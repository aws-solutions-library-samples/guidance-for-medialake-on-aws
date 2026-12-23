/**
 * Compile a Prompt Service prompt for a GENERATION request (prompts v3).
 *
 * `/generate/image`, `/generate/audio` and `/generate/video` take a `prompt`
 * reference and a `media[]` list beside the inline `input`. Generation providers
 * take one text and a few purpose-named media fields, never a message list, so the
 * compiled IR is flattened here, at submission: the text becomes `input.prompt`
 * and each media part is handed back with its purpose for the route to place
 * (`source` → image-to-image input, `first_frame` → a video's first frame).
 *
 * Compiled at submission rather than at dequeue because the request is REJECTED
 * here when the prompt or its variables are wrong (a 4xx now, not a job that
 * fails minutes later), and because the worker reads a plain `input` whatever the
 * caller wrote. Media refs are not presigned: the worker resolves assets with its
 * own role as it already does for `input.image`.
 */

import { isTextPart, type AssetRef, type PromptSettings } from '../domain/prompt-ir.js';
import { flattenIrToPrompt, resolveIrMedia } from '../domain/ir-translator.js';
import { resolvePrompt } from '../infra/prompt-resolver.js';
import type { RequestContext } from '../domain/models.js';
import { InvocationInputError } from './errors.js';

/** A prompt reference as the generation schemas carry it. */
export interface GenerationPromptRef {
    type: 'prompt_service';
    promptRef?: {
        promptId: string;
        range?: string;
        label?: string;
        version?: string;
        draft?: boolean;
    };
    inline?: Record<string, unknown>;
    variables: Record<string, unknown>;
}

/** One `media[]` entry: the value of a media variable, by name. */
export interface GenerationMediaInput {
    name: string;
    purpose?: string;
    ref: {
        kind: 's3' | 'url' | 'asset';
        bucket?: string;
        key?: string;
        url?: string;
        assetId?: string;
        accepts?: string[];
    };
}

/** A media ref in the shape `input.image` takes, so the worker resolves it as it does today. */
export interface GenerationMediaRef {
    kind: 'url' | 'asset';
    url?: string;
    assetId?: string;
    accepts?: string[];
}

/** A compiled media part, placed by purpose. */
export interface GenerationMediaPart {
    purpose: string;
    name?: string;
    /** `image`, `video`, `audio`, `voice`, `file` — the IR part type. */
    mediaClass: string;
    /** Absent for a reference-library part, which has a `library` or `resourceId` instead. */
    ref?: GenerationMediaRef;
    strength?: number | null;
    library?: { collectionId: string; kind: string } | null;
    resourceId?: string | null;
}

/** Prompt attribution the job carries so its ledger row names the prompt. */
export interface GenerationPromptAttribution {
    promptId: string;
    promptVersion: string | null;
    promptLabel: string | null;
    promptRange: string | null;
    promptName: string;
    promptSlug: string;
    contentDigest: string;
    executionSource?: string;
}

export interface CompiledGenerationPrompt {
    /** The flattened text the provider receives. */
    text: string;
    /** Media parts in IR order, with the purpose the prompt declared. */
    media: GenerationMediaPart[];
    /** The prompt's neutral settings; the worker maps them per provider. */
    settings: PromptSettings;
    attribution: GenerationPromptAttribution;
}

/**
 * Compile the prompt with `media[]` merged into its variables and flatten the IR.
 *
 * @throws {InvocationInputError} a media entry the Prompt Service cannot take (an `s3` ref)
 * @throws {PromptNotFoundError} / {PromptVariableError} from the compile, rendered 4xx
 */
export async function compileGenerationPrompt(args: {
    prompt: GenerationPromptRef;
    media?: GenerationMediaInput[];
    ctx: Pick<RequestContext, 'tenantId' | 'onBehalfOf' | 'executionSource'>;
}): Promise<CompiledGenerationPrompt> {
    const variables = { ...args.prompt.variables };
    for (const entry of args.media ?? []) {
        variables[entry.name] = mediaVariableValue(entry);
    }

    const compiled = await resolvePrompt({ ...args.prompt, variables } as never, {
        tenantId: args.ctx.tenantId,
        onBehalfOf: args.ctx.onBehalfOf,
    });

    // The text only: URLs pass through, an asset part stays unresolved here on
    // purpose (the worker fetches it), and `flattenIrToPrompt` ignores unresolved
    // parts rather than naming them in the text.
    const resolved = await resolveIrMedia(compiled.ir, async (part) => part.ref?.url ?? null);
    const { prompt: text } = flattenIrToPrompt(resolved);

    const suppliedPurpose = new Map((args.media ?? []).map((m) => [m.name, m.purpose]));
    const media: GenerationMediaPart[] = [];
    for (const message of compiled.ir.messages) {
        for (const part of message.parts) {
            if (isTextPart(part)) continue;
            const ref = mediaRefOf(part.ref);
            if (!ref && !part.library && !part.resourceId) continue;
            media.push({
                purpose: part.purpose ?? (part.name ? suppliedPurpose.get(part.name) : undefined) ?? 'context',
                ...(part.name ? { name: part.name } : {}),
                mediaClass: String(part.type ?? 'file'),
                ...(ref ? { ref } : {}),
                ...(part.strength !== undefined && part.strength !== null ? { strength: part.strength } : {}),
                ...(part.library ? { library: part.library } : {}),
                ...(part.resourceId ? { resourceId: part.resourceId } : {}),
            });
        }
    }

    return {
        text,
        media,
        settings: compiled.settings ?? {},
        attribution: {
            promptId: compiled.promptId,
            promptVersion: compiled.version,
            promptLabel: compiled.label ?? null,
            promptRange: compiled.range ?? null,
            promptName: compiled.name,
            promptSlug: compiled.slug,
            contentDigest: compiled.contentDigest,
            ...(args.ctx.executionSource || compiled.draft
                ? { executionSource: args.ctx.executionSource ?? 'test' }
                : {}),
        },
    };
}

/** The first media part with one of the given purposes, in IR order. */
export function mediaForPurpose(
    media: GenerationMediaPart[],
    ...purposes: string[]
): GenerationMediaRef | undefined {
    for (const purpose of purposes) {
        const found = media.find((m) => m.purpose === purpose && m.ref);
        if (found) return found.ref;
    }
    return undefined;
}

/** Every asset id the compiled media names — the generation's provenance (`sourceAssetIds`). */
export function assetIdsOf(media: GenerationMediaPart[]): string[] {
    const ids = new Set<string>();
    for (const part of media) {
        if (part.ref?.kind === 'asset' && part.ref.assetId) ids.add(part.ref.assetId);
    }
    return [...ids];
}

/** A `media[]` entry as the value of the prompt's media variable (`{assetId, accepts?}` or `{url}`). */
function mediaVariableValue(entry: GenerationMediaInput): Record<string, unknown> {
    const { ref } = entry;
    if (ref.kind === 'asset' && ref.assetId) {
        const accepts = ref.accepts?.some((a) => a.includes('original')) ? 'original' : undefined;
        return { assetId: ref.assetId, ...(accepts ? { accepts } : {}) };
    }
    if (ref.kind === 'url' && ref.url) {
        return { url: ref.url };
    }
    throw new InvocationInputError(
        `media '${entry.name}': a prompt media variable takes an asset reference or a URL, not an s3 location`,
    );
}

function mediaRefOf(ref: AssetRef | null | undefined): GenerationMediaRef | null {
    if (!ref) return null;
    if (ref.kind === 'asset' && ref.assetId) {
        return {
            kind: 'asset',
            assetId: ref.assetId,
            ...(ref.accepts === 'original' ? { accepts: ['source/original'] } : {}),
        };
    }
    if (ref.kind === 'url' && ref.url) return { kind: 'url', url: ref.url };
    return null;
}
