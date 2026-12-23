/**
 * IR → wire translation for AI-SDK destinations.
 *
 * The Prompt Service hands over a provider-agnostic IR whose media parts carry
 * asset REFERENCES; `execute-invocation` resolves those to fetchable URLs
 * ({@link resolveIrMedia}) before this module turns the IR into `ModelMessage[]`
 * for the Vercel AI SDK, which then speaks Bedrock's, Fireworks' or any other
 * adapter's dialect. Everything provider-specific that CAN be expressed
 * generically is expressed here once, so no adapter re-derives it.
 *
 * A text part's `cacheBoundary` becomes a Bedrock `cachePoint` when the fit check
 * said the model honours caching; other providers ignore it.
 *
 * Destinations with no messages array at all (fal, TwelveLabs Pegasus) do NOT go
 * through here — see `infra/pegasus-adapter.ts` and `flattenIrToPrompt`.
 *
 * Pure TypeScript — NO AWS SDK imports.
 *
 */

// `ProviderMetadata` is the exported alias of the SDK's `ProviderOptions` type
// (`ProviderOptions` itself is internal to the module). Its values are
// `JSONValue`, not `unknown`, which is why `cacheOptions` is typed against it
// rather than a loose record.
import type { ModelMessage, FilePart, ImagePart, ProviderMetadata, TextPart } from 'ai';
import type { DestinationProfile } from './destination-profile.js';
import type {
    IntermediateRepresentation,
    IrMediaPart,
    IrRole,
    IrTextPart,
} from './prompt-ir.js';
import { isTextPart } from './prompt-ir.js';

/**
 * A media part whose reference has been resolved to a URL the provider can fetch
 * (`execute-invocation` does this through the Assets service). `url` is null
 * when resolution was impossible; the translator then names the problem in text.
 */
export interface ResolvedMediaPart extends IrMediaPart {
    url: string | null;
    /** Why `url` is null, when it is. */
    unresolved?: string;
}

/** An IR whose media parts carry resolved URLs. */
export interface ResolvedIr {
    messages: { role: IrRole; parts: (IrTextPart | ResolvedMediaPart)[] }[];
}

/**
 * Attach resolved URLs to an IR's media parts in order. `resolve` is called once per
 * media part; a thrown error becomes an `unresolved` reason rather than a failed run,
 * so the request echo names the part that could not be fetched.
 */
export async function resolveIrMedia(
    ir: IntermediateRepresentation,
    resolve: (part: IrMediaPart) => Promise<string | null>,
): Promise<ResolvedIr> {
    const messages: ResolvedIr['messages'] = [];
    for (const message of ir.messages) {
        const parts: (IrTextPart | ResolvedMediaPart)[] = [];
        for (const part of message.parts) {
            if (isTextPart(part)) {
                parts.push(part);
                continue;
            }
            try {
                const url = await resolve(part);
                parts.push({ ...part, url, ...(url ? {} : { unresolved: 'no URL could be resolved' }) });
            } catch (error) {
                parts.push({
                    ...part,
                    url: null,
                    unresolved: error instanceof Error ? error.message : String(error),
                });
            }
        }
        messages.push({ role: message.role, parts });
    }
    return { messages };
}

/** A part of a user message that the AI SDK accepts. */
type UserPart = TextPart | ImagePart | FilePart;

/**
 * Coarse media class → MIME type for the AI SDK's `mediaType` hint.
 *
 * The IR carries a coarse class (`image`, `video`) rather than a concrete MIME
 * type, because the Prompt Service does not know the asset. These are the
 * widely-accepted defaults per class; a URL with a recognizable extension
 * overrides them in {@link mimeTypeForUrl}.
 */
const DEFAULT_MIME_BY_CLASS: Record<string, string> = {
    image: 'image/jpeg',
    video: 'video/mp4',
    audio: 'audio/mpeg',
    file: 'application/pdf',
};

/** Extension → MIME, for the cases a URL actually tells us the format. */
const MIME_BY_EXTENSION: Record<string, string> = {
    png: 'image/png',
    jpg: 'image/jpeg',
    jpeg: 'image/jpeg',
    gif: 'image/gif',
    webp: 'image/webp',
    mp4: 'video/mp4',
    mov: 'video/quicktime',
    webm: 'video/webm',
    mp3: 'audio/mpeg',
    wav: 'audio/wav',
    m4a: 'audio/mp4',
    flac: 'audio/flac',
    ogg: 'audio/ogg',
    pdf: 'application/pdf',
    txt: 'text/plain',
    csv: 'text/csv',
    json: 'application/json',
};

/**
 * Schemes a provider can actually retrieve.
 *
 * `data:` is included because an inline data URL is self-contained and needs no
 * fetch; `s3:`, `file:`, and anything else are not reachable from a provider's
 * network.
 */
const FETCHABLE_PROTOCOLS = new Set(['https:', 'http:', 'data:']);

/**
 * Parse a media URL, returning it only if a provider could actually retrieve it.
 *
 * Exported so the ad-hoc (non-prompt) invoke path applies the identical rule —
 * two reachability checks that disagree is how one of them ends up being the
 * weaker one.
 */
export function fetchableMediaUrl(raw: string): URL | null {
    let url: URL;
    try {
        url = new URL(raw);
    } catch {
        return null;
    }
    return FETCHABLE_PROTOCOLS.has(url.protocol) ? url : null;
}

/** Best-effort MIME type for a media URL, falling back to its coarse class. */
export function mimeTypeForUrl(url: string, mediaClass: string): string {
    // Strip query/fragment first: a presigned URL's `?X-Amz-...` would otherwise
    // swallow the extension and every S3 media part would get the class default.
    const path = url.split(/[?#]/)[0] ?? '';
    const ext = path.split('.').pop()?.toLowerCase();
    if (ext && MIME_BY_EXTENSION[ext]) return MIME_BY_EXTENSION[ext];
    return DEFAULT_MIME_BY_CLASS[mediaClass] ?? 'application/octet-stream';
}

/**
 * Cache-boundary provider options for a part the author marked `cacheable`.
 *
 * Bedrock is the only installed destination with an explicit cache-point
 * protocol, and `@ai-sdk/amazon-bedrock` reads exactly this shape
 * (`providerMetadata.bedrock.cachePoint`). Other destinations get no options at
 * all rather than an empty object, so a request body is never padded with a
 * meaningless key.
 */
function cacheOptions(
    part: IrTextPart | ResolvedMediaPart,
    profile: DestinationProfile,
    options: TranslateOptions,
): { providerOptions?: ProviderMetadata } {
    if (!isTextPart(part) || !part.cacheBoundary) return {};
    if (options.useCacheBoundaries === false) return {};
    if (!profile.supportsPromptCaching || profile.providerId !== 'bedrock') return {};
    return { providerOptions: { bedrock: { cachePoint: { type: 'default' } } } };
}

/**
 * Turn a resolved media part into the AI SDK part that carries it.
 *
 * `image` becomes an `ImagePart` because providers have a dedicated image slot
 * with its own size and format handling; everything else becomes a `FilePart`,
 * the SDK's general binary channel. Both take a `URL` — never bytes — so a 2 GB
 * video is fetched by the provider rather than base64-inflated through a Lambda.
 */
function mediaPartFor(part: ResolvedMediaPart): UserPart | null {
    const label = part.name ? `'${part.name}'` : part.type;
    if (!part.url) {
        // Dropping it silently would send a prompt that reads as if the media were
        // attached, so surface it as text the caller can see in the request echo.
        return { type: 'text', text: `[unresolvable media reference ${label}: ${part.unresolved ?? 'no URL'}]` };
    }
    const mediaClass = String(part.type ?? 'file');
    const mimeType = mimeTypeForUrl(part.url, mediaClass);

    let url: URL;
    try {
        url = new URL(part.url);
    } catch {
        return { type: 'text', text: `[unresolvable media reference ${label}: ${part.url}]` };
    }

    // Parseability is not reachability. `new URL('s3://bucket/key')` succeeds but
    // no provider can fetch it.
    if (!FETCHABLE_PROTOCOLS.has(url.protocol)) {
        return {
            type: 'text',
            text: `[media reference ${label} requires a fetchable https URL, got '${url.protocol.replace(':', '')}': ${part.url}]`,
        };
    }

    if (part.type === 'image') {
        return { type: 'image', image: url, mediaType: mimeType };
    }
    return { type: 'file', data: url, mediaType: mimeType };
}


/** Convert one IR part into zero or more AI SDK user parts. */
function translatePart(
    part: IrTextPart | ResolvedMediaPart,
    profile: DestinationProfile,
    options: TranslateOptions,
): UserPart[] {
    if (isTextPart(part)) {
        const text = part.text?.trim();
        if (text) return [{ type: 'text', text, ...cacheOptions(part, profile, options) }];
        // An empty text part that only carries a boundary: nothing to send.
        return [];
    }
    if (part.library || part.resourceId) {
        // A reference-library entry has no chat representation; the generation
        // translator maps it. On a chat model its samples arrive as resolved media.
        if (!part.url) return [];
    }
    const media = mediaPartFor(part);
    return media ? [media] : [];
}


/**
 * Map an IR role onto an AI SDK role.
 *
 * `tool` becomes `user`: a real `tool` message requires a `toolCallId` pairing
 * with a preceding tool call, which a rendered prompt has no way to supply, and
 * an unpaired tool message is rejected by every provider.
 */
function translateRole(role: IrRole): 'system' | 'user' | 'assistant' {
    switch (role) {
        case 'system':
        case 'assistant':
            return role;
        case 'user':
        case 'tool':
        default:
            return 'user';
    }
}

/** Concatenate the text of a set of parts, dropping non-text ones. */
function textOnly(parts: UserPart[]): string {
    return parts
        .filter((p): p is TextPart => p.type === 'text')
        .map((p) => p.text)
        .join('\n\n');
}

export interface TranslateOptions {
    /**
     * Extra instruction appended as a final system message — used by best-effort
     * structured output to state the required output shape.
     */
    appendSystemInstruction?: string;
    /** From the fit check: emit cache boundaries for this model (default true). */
    useCacheBoundaries?: boolean;
}

/**
 * Translate a resolved IR into `ModelMessage[]` for the AI SDK.
 *
 * Media inside a system message is deferred into a user message: the SDK's system
 * message is `content: string` and cannot carry parts.
 */
export function translateIrToCoreMessages(
    ir: ResolvedIr,
    profile: DestinationProfile,
    options: TranslateOptions = {},
): ModelMessage[] {
    const messages: ModelMessage[] = [];

    for (const irMessage of ir.messages) {
        const role = translateRole(irMessage.role);
        const parts = irMessage.parts.flatMap((p) => translatePart(p, profile, options));
        if (parts.length === 0) continue;

        if (role === 'system') {
            const systemText = textOnly(parts);
            const nonText = parts.filter((p) => p.type !== 'text');
            if (systemText) {
                const cached = parts.find((p) => p.type === 'text' && 'providerOptions' in p) as
                    | (TextPart & { providerOptions?: ProviderMetadata })
                    | undefined;
                messages.push({
                    role: 'system',
                    content: systemText,
                    ...(cached?.providerOptions ? { providerOptions: cached.providerOptions } : {}),
                });
            }
            if (nonText.length) {
                messages.push({ role: 'user', content: nonText as UserPart[] });
            }
            continue;
        }

        if (role === 'assistant') {
            const assistantText = textOnly(parts);
            if (assistantText) messages.push({ role: 'assistant', content: assistantText });
            continue;
        }

        messages.push({ role: 'user', content: parts });
    }

    if (options.appendSystemInstruction) {
        messages.push({ role: 'system', content: options.appendSystemInstruction });
    }

    // Every provider requires at least one message. An IR that renders to nothing
    // would otherwise fail deep inside the provider SDK with an opaque error.
    if (messages.length === 0) {
        throw new Error('Prompt rendered to an empty message list — the body produced no content');
    }

    return messages;
}

/**
 * Flatten a resolved IR into one prompt string plus its media, for destinations
 * with no messages array at all (fal, TwelveLabs Pegasus, the generation
 * translator).
 *
 * Role labels are prefixed in prose (`System: …`) only when the prompt has more
 * than one role; a single-turn prompt prefixed with "User:" reads as transcript
 * noise to a model that has no role concept.
 */
export interface FlattenedPrompt {
    prompt: string;
    /** Media in IR order with purpose and name, so a translator can map by purpose. */
    media: {
        url: string;
        mediaClass: string;
        name?: string;
        purpose?: string;
        strength?: number | null;
        controlType?: string | null;
        library?: ResolvedMediaPart['library'];
        resourceId?: string | null;
    }[];
}

/**
 * How a destination writes a media part INTO its prompt text. Called once per
 * media part, with its 1-based index among the media of the same class; the token
 * returned is spliced where the part sat in the author's text (Pegasus `<@name>`,
 * Kling `@Element1` / `<<<voice_1>>>`). `null` leaves the text alone: the media is
 * attached by purpose, which is every destination without inline references.
 */
export type InlineTokenRenderer = (part: ResolvedMediaPart, indexInClass: number) => string | null;

/** Pegasus names a media source in the prompt as `<@name>`; the main video is `main`. */
export const pegasusInlineToken: InlineTokenRenderer = (part) =>
    part.purpose === 'reference' && part.name ? `<@${part.name}>` : null;

/** Kling O1 (fal): `@Element1` for the Nth subject element, `<<<voice_1>>>` for the Nth voice. */
export const klingInlineToken: InlineTokenRenderer = (part, index) => {
    if (part.purpose === 'subject' && part.type === 'image') return `@Element${index}`;
    if (part.purpose === 'voice' || part.type === 'audio') return `<<<voice_${index}>>>`;
    return null;
};

export function flattenIrToPrompt(ir: ResolvedIr, inlineToken?: InlineTokenRenderer): FlattenedPrompt {
    const chunks: string[] = [];
    const media: FlattenedPrompt['media'] = [];
    const indexByClass = new Map<string, number>();

    const distinctRoles = new Set(ir.messages.map((m) => m.role));
    const labelRoles = distinctRoles.size > 1;

    for (const message of ir.messages) {
        const label = labelRoles ? roleLabel(message.role) : '';
        // Text on either side of a media part joins with a space, so a token spliced
        // where the author wrote `{{media photo}}` reads as part of its sentence; two
        // text parts with nothing between them (a cache boundary) stay paragraphs.
        let run = '';
        let afterMedia = false;
        const flush = () => {
            const text = run.trim();
            if (text) chunks.push(label ? `${label} ${text}` : text);
            run = '';
        };
        for (const part of message.parts) {
            if (isTextPart(part)) {
                const text = part.text?.trim();
                if (!text) continue;
                if (run && afterMedia) run = `${run} ${text}`;
                else {
                    flush();
                    run = text;
                }
                afterMedia = false;
                continue;
            }
            if (part.url || part.library || part.resourceId) {
                const mediaClass = String(part.type ?? 'file');
                const index = (indexByClass.get(mediaClass) ?? 0) + 1;
                indexByClass.set(mediaClass, index);
                const token = inlineToken?.(part, index) ?? null;
                if (token) run = run ? `${run} ${token}` : token;
                afterMedia = true;
                media.push({
                    url: part.url ?? '',
                    mediaClass,
                    name: part.name,
                    purpose: part.purpose ?? 'context',
                    strength: part.strength ?? null,
                    controlType: part.controlType ?? null,
                    library: part.library ?? null,
                    resourceId: part.resourceId ?? null,
                });
            }
        }
        flush();
    }

    return { prompt: chunks.join('\n\n'), media };
}

/** Prose role prefix for a flattened prompt. */
function roleLabel(role: IrRole): string {
    switch (role) {
        case 'system':
            return 'System:';
        case 'assistant':
            return 'Assistant:';
        case 'user':
            return 'User:';
        case 'tool':
            return 'Tool result:';
        default:
            return '';
    }
}
