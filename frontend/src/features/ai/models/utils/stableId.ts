/**
 * Preview of the alias id the Models Service will derive from a display name.
 *
 * Mirrors `backend/src/models/domain/stable-id.ts::slugifyModelId` byte for byte.
 * The dialog shows it so the person creating an alias — and anyone authoring a
 * template that will reference it — can see the stable handle before it exists.
 * The server remains the authority: it also appends `-2`, `-3`, … on a collision,
 * which the client cannot know, so this is a preview and never submitted.
 */

const MODEL_ID_MAX_LENGTH = 64;
const FALLBACK_SLUG = 'alias';

export function previewAliasId(displayName: string): string {
  const slug = displayName
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '');
  const base = slug || FALLBACK_SLUG;
  return base.slice(0, MODEL_ID_MAX_LENGTH).replace(/-+$/, '') || FALLBACK_SLUG;
}
