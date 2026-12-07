/**
 * Stable ids for catalog records that other systems reference by id.
 *
 * WHY DERIVED, NOT TYPED — AND NOT A UUID EITHER
 *
 * An alias id is the handle a pipeline node stores (`{kind:'alias', aliasId}`), an
 * agent pins as its model, and a shipped template body may name. Asking the person
 * who creates the alias to type that handle made the create form look like it
 * wanted an identifier, and most people either copied the display name or invented
 * something nothing else would predict. A uuid would be worse: nothing authored
 * before a tenant exists could name it, so every template would need re-pointing
 * by hand on every installation.
 *
 * The id is therefore the SLUG OF THE DISPLAY NAME — `"Fast Chat"` → `fast-chat` —
 * which is deterministic, so a template author who knows the name knows the id,
 * and it already satisfies `ModelIdSchema`'s grammar (lowercase, digits, hyphens,
 * ≤ 64). A collision within the tenant gets `-2`, `-3`, …: the person only ever
 * typed one label, so disambiguating is the service's job, not theirs to retype.
 * The id is still accepted explicitly on the API for scripted or template-driven
 * creation that has a specific handle in mind.
 */

/** Matches `ModelIdSchema` in `api/models.ts`. */
export const MODEL_ID_MAX_LENGTH = 64;

/** Fallback when a display name has nothing slug-able (`"★★★"`). */
const FALLBACK_SLUG = 'alias';

/**
 * Lowercase `displayName` into a hyphenated slug within the model-id grammar.
 *
 * Never returns an empty string, so the uniqueness loop always has a base to
 * suffix.
 */
export function slugifyModelId(displayName: string): string {
    const slug = displayName
        .trim()
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, '-')
        .replace(/^-+|-+$/g, '');
    const base = slug || FALLBACK_SLUG;
    return base.slice(0, MODEL_ID_MAX_LENGTH).replace(/-+$/, '') || FALLBACK_SLUG;
}

/**
 * A tenant-unique model id for `displayName`.
 *
 * `isTaken` answers whether a candidate already exists. The first candidate is the
 * bare slug; collisions get `-2`, `-3`, … with the base trimmed so the result stays
 * within {@link MODEL_ID_MAX_LENGTH}.
 */
export async function deriveModelId(
    displayName: string,
    isTaken: (candidate: string) => Promise<boolean>,
): Promise<string> {
    const base = slugifyModelId(displayName);
    if (!(await isTaken(base))) return base;

    for (let counter = 2; ; counter += 1) {
        const suffix = `-${counter}`;
        const trimmed = base.slice(0, MODEL_ID_MAX_LENGTH - suffix.length).replace(/-+$/, '');
        const candidate = `${trimmed}${suffix}`;
        if (!(await isTaken(candidate))) return candidate;
    }
}
