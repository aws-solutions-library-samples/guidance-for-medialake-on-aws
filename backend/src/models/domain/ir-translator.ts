/**
 * IR → wire translation for AI-SDK destinations.
 *
 * The Prompt Service hands over a provider-agnostic IR; this module turns it into
 * `ModelMessage[]` for the Vercel AI SDK, which then speaks Bedrock's, Fireworks',
 * or any other adapter's dialect. Everything provider-specific that CAN be
 * expressed generically is expressed here once, so no adapter re-derives it.
 *
 * v1 collapsed this whole step into `JSON.stringify(content)`, which turned an
 * image reference into the literal text `{"type":"media",...}` and made every
 * multimodal prompt silently useless. Each mapping below exists because a part
 * type has a real wire representation that a string does not.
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
    EntityAnchor,
    IntermediateRepresentation,
    IrMessage,
    IrPart,
    IrRole,
} from './prompt-ir.js';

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
    part: IrPart,
    profile: DestinationProfile,
): { providerOptions?: ProviderMetadata } {
    if (!part.cacheable || !profile.supportsPromptCaching) return {};
    if (profile.providerId !== 'bedrock') return {};
    return { providerOptions: { bedrock: { cachePoint: { type: 'default' } } } };
}

/**
 * How an entity anchor is described to a destination without native named media
 * sources.
 *
 * The capability gate already rejects a prompt that REQUIRES anchors on such a
 * destination. This path handles the softer case: anchors are present but the
 * prompt does not depend on the `<@name>` mechanic, so the image is still sent
 * and the name is introduced in prose. Naming it in text is what lets a
 * subsequent `<@name>` mention in the body still refer to something.
 */
function entityAnchorParts(anchors: EntityAnchor[], profile: DestinationProfile): UserPart[] {
    const parts: UserPart[] = [];
    for (const anchor of anchors) {
        const label = anchor.description
            ? `Reference image for "${anchor.name}": ${anchor.description}`
            : `Reference image for "${anchor.name}".`;
        parts.push({ type: 'text', text: label });
        const mediaPart = mediaPartFor(
            { type: 'image_ref', mediaUrl: anchor.mediaUrl, mediaType: anchor.mediaType },
            profile,
        );
        if (mediaPart) parts.push(mediaPart);
    }
    return parts;
}

/**
 * Turn a media IR part into the AI SDK part that carries it.
 *
 * `image_ref` becomes an `ImagePart` because providers have a dedicated image
 * slot with its own size and format handling; everything else becomes a
 * `FilePart`, which is the SDK's general binary channel. Both take a `URL` —
 * never bytes — so a 2 GB video is fetched by the provider rather than
 * base64-inflated through a Lambda with a 6 MB response limit.
 */
function mediaPartFor(part: IrPart, profile: DestinationProfile): UserPart | null {
    if (!part.mediaUrl) return null;
    const mediaClass = String(part.mediaType ?? 'file');
    const mimeType = mimeTypeForUrl(part.mediaUrl, mediaClass);

    let url: URL;
    try {
        url = new URL(part.mediaUrl);
    } catch {
        // A non-absolute media URL cannot be fetched by a provider. Dropping it
        // silently would send a prompt that reads as if the media were attached,
        // so surface it as text the caller can see in the request echo.
        return { type: 'text', text: `[unresolvable media reference: ${part.mediaUrl}]` };
    }

    // Parseability is not reachability. `new URL('s3://bucket/key')` succeeds —
    // the URL spec accepts any scheme — but no provider can fetch it, so a
    // bare-`try/catch` guard would hand Bedrock an `s3://` image and get an
    // opaque provider error. Presigning belongs to the caller (the `presign-url`
    // node exists for it), so name the problem instead.
    if (!FETCHABLE_PROTOCOLS.has(url.protocol)) {
        return {
            type: 'text',
            text: `[media reference requires a presigned https URL, got '${url.protocol.replace(':', '')}': ${part.mediaUrl}]`,
        };
    }

    if (part.type === 'image_ref') {
        return { type: 'image', image: url, mediaType: mimeType, ...cacheOptions(part, profile) };
    }
    return { type: 'file', data: url, mediaType: mimeType, ...cacheOptions(part, profile) };
}

/** Render a schema part as the JSON block the model is meant to read. */
function schemaPartText(part: IrPart): string | null {
    if (!part.jsonSchema) return part.text?.trim() || null;
    const block = JSON.stringify(part.jsonSchema, null, 2);
    const prefix = part.text?.trim();
    return prefix ? `${prefix}\n${block}` : block;
}

/** Convert one IR part into zero or more AI SDK user parts. */
function translatePart(part: IrPart, profile: DestinationProfile): UserPart[] {
    switch (part.type) {
        case 'text': {
            const text = part.text?.trim();
            return text ? [{ type: 'text', text, ...cacheOptions(part, profile) }] : [];
        }
        case 'image_ref':
        case 'video_ref':
        case 'audio_ref':
        case 'file_ref': {
            const media = mediaPartFor(part, profile);
            return media ? [media] : [];
        }
        case 'json_schema':
        case 'schema_ref': {
            // The renderer already resolved a `schema_ref` to text; a
            // `json_schema` part still carries the raw schema. Either way this is
            // a schema the model READS (reference-in-prompt), not the output
            // contract — that travels separately and is enforced by the caller.
            const text = schemaPartText(part);
            return text ? [{ type: 'text', text, ...cacheOptions(part, profile) }] : [];
        }
        case 'entity_ref': {
            // A single anchor inline in the body: emit its label then its image,
            // so the `<@name>` mention in the surrounding prose has a referent.
            const parts: UserPart[] = [];
            const label = part.entityName
                ? part.text
                    ? `"${part.entityName}": ${part.text}`
                    : `Reference image for "${part.entityName}".`
                : part.text?.trim();
            if (label) parts.push({ type: 'text', text: label });
            const media = mediaPartFor({ ...part, type: 'image_ref' }, profile);
            if (media) parts.push(media);
            return parts;
        }
        default:
            return [];
    }
}

/**
 * Map an IR role onto an AI SDK role.
 *
 * `none` means the prompt was authored for a destination with no role concept.
 * On a destination that HAS roles it becomes `user`, which is the only role
 * guaranteed to accept arbitrary content everywhere. `tool` also becomes `user`:
 * a real `tool` message requires a `toolCallId` pairing with a preceding tool
 * call, which a rendered prompt has no way to supply, and an unpaired tool
 * message is rejected by every provider.
 */
function translateRole(role: IrRole): 'system' | 'user' | 'assistant' {
    switch (role) {
        case 'system':
        case 'assistant':
            return role;
        case 'user':
        case 'tool':
        case 'none':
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
     * Extra instruction appended as a final system message — used by
     * `prompt_instructed` enforcement to state the required output shape.
     */
    appendSystemInstruction?: string;
}

/**
 * Translate the IR into `ModelMessage[]` for the AI SDK.
 *
 * Entity anchors are prepended to the first user message rather than appended:
 * a reference image has to be established before the prose that mentions it,
 * exactly as a human reader would need.
 */
export function translateIrToCoreMessages(
    ir: IntermediateRepresentation,
    profile: DestinationProfile,
    options: TranslateOptions = {},
): ModelMessage[] {
    const messages: ModelMessage[] = [];
    const anchorParts = ir.entityAnchors.length ? entityAnchorParts(ir.entityAnchors, profile) : [];
    let anchorsEmitted = anchorParts.length === 0;

    for (const irMessage of ir.messages) {
        const role = translateRole(irMessage.role);
        const parts = irMessage.parts.flatMap((p) => translatePart(p, profile));
        if (parts.length === 0) continue;

        if (role === 'system') {
            // A system message is `content: string` in the SDK — no parts array —
            // so media in a system segment cannot be represented. Text is kept;
            // anything else would have to be dropped silently, so it is instead
            // deferred into the first user message below.
            const systemText = textOnly(parts);
            const nonText = parts.filter((p) => p.type !== 'text');
            if (systemText) messages.push({ role: 'system', content: systemText });
            if (nonText.length) {
                messages.push({ role: 'user', content: nonText as UserPart[] });
            }
            continue;
        }

        if (role === 'assistant') {
            // Assistant turns come from conversation history, which the renderer
            // emits as text only.
            const assistantText = textOnly(parts);
            if (assistantText) messages.push({ role: 'assistant', content: assistantText });
            continue;
        }

        const content = anchorsEmitted ? parts : [...anchorParts, ...parts];
        anchorsEmitted = true;
        messages.push({ role: 'user', content });
    }

    // Anchors declared but no user message to attach them to: emit them alone
    // rather than dropping the media the author explicitly attached.
    if (!anchorsEmitted) {
        messages.push({ role: 'user', content: anchorParts });
    }

    if (options.appendSystemInstruction) {
        messages.push({ role: 'system', content: options.appendSystemInstruction });
    }

    // Every provider requires at least one message. An IR that renders to nothing
    // (all segments conditional-skipped) would otherwise fail deep inside the
    // provider SDK with an opaque error.
    if (messages.length === 0) {
        throw new Error(
            'Prompt rendered to an empty message list — every segment was skipped by its conditional or produced no content',
        );
    }

    return messages;
}

/**
 * Flatten the IR into one prompt string plus its media, for destinations with no
 * messages array at all (fal, TwelveLabs Pegasus).
 *
 * Role labels are prefixed in prose (`System: …`) rather than dropped, because
 * losing the distinction between an instruction and the content it applies to
 * changes what the prompt asks. The capability gate independently rejects
 * prompts whose roles are load-bearing (`needsRoles`), so this path only ever
 * sees prompts that tolerate flattening.
 */
export interface FlattenedPrompt {
    prompt: string;
    /** Media URLs in IR order, coarse class preserved. */
    media: { url: string; mediaClass: string; entityName?: string }[];
}

export function flattenIrToPrompt(ir: IntermediateRepresentation): FlattenedPrompt {
    const chunks: string[] = [];
    const media: FlattenedPrompt['media'] = [];

    for (const anchor of ir.entityAnchors) {
        media.push({ url: anchor.mediaUrl, mediaClass: String(anchor.mediaType), entityName: anchor.name });
    }

    // Label roles only when the prompt actually has more than one. A
    // single-turn prompt prefixed with "User:" reads as transcript noise to a
    // model that has no role concept, and Pegasus prompts are overwhelmingly
    // single-turn.
    const distinctRoles = new Set(ir.messages.map((m) => m.role));
    const labelRoles = distinctRoles.size > 1;

    for (const message of ir.messages) {
        const label = labelRoles ? roleLabel(message.role) : '';
        for (const part of message.parts) {
            switch (part.type) {
                case 'text': {
                    const text = part.text?.trim();
                    if (text) chunks.push(label ? `${label} ${text}` : text);
                    break;
                }
                case 'json_schema':
                case 'schema_ref': {
                    const text = schemaPartText(part);
                    if (text) chunks.push(text);
                    break;
                }
                case 'image_ref':
                case 'video_ref':
                case 'audio_ref':
                case 'file_ref': {
                    if (part.mediaUrl) {
                        media.push({ url: part.mediaUrl, mediaClass: String(part.mediaType ?? 'file') });
                    }
                    break;
                }
                case 'entity_ref': {
                    if (part.mediaUrl && part.entityName) {
                        media.push({
                            url: part.mediaUrl,
                            mediaClass: String(part.mediaType ?? 'image'),
                            entityName: part.entityName,
                        });
                    }
                    if (part.text?.trim()) chunks.push(part.text.trim());
                    break;
                }
            }
        }
    }

    return { prompt: chunks.join('\n\n'), media };
}

/** Prose role prefix for a flattened prompt; empty for roleless content. */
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
        case 'none':
        default:
            return '';
    }
}
