/**
 * A shared, reference-counted cache of uploaded cover image URLs.
 *
 * An uploaded cover is stored in a private bucket. The API answers the read check with a
 * short-lived URL (`{ url, expiresAt }`) and the image element loads that URL directly: the
 * request to the bucket carries no credentials, so it needs no CORS rule. Several surfaces can
 * show the same cover at once (a card, the detail header, the picker preview): they share one
 * lookup. An entry is dropped, and an in-flight lookup aborted, when the last holder lets go; a
 * URL close to its expiry is looked up again for the next holder.
 */

import { logger } from '@/utils/logger';
import { getData } from '../api/http';

/** What `collections/{id}/cover/{slot}/image-url` answers. */
interface CoverImageUrlAnswer {
  url: string;
  /** ISO 8601, UTC. */
  expiresAt: string;
}

/** A URL this close to its expiry is not handed out again. */
const EXPIRY_MARGIN_MS = 30_000;

interface Entry {
  holders: number;
  controller: AbortController;
  promise: Promise<string>;
  /** Epoch ms after which the URL must not be reused; set once the answer arrived. */
  validUntil: number;
}

const entries = new Map<string, Entry>();

/** The cache key of one stored image: the path plus the version that replaced it. */
export function coverImageKey(path: string, version?: string | number): string {
  return `${path}|${version ?? ''}`;
}

export interface CoverImageHold {
  /** Resolves to the image URL; rejects when the lookup fails (never when it is released). */
  promise: Promise<string>;
  release: () => void;
}

/** Take one hold on an image, looking its URL up when nobody has a fresh one yet. */
export function acquireCoverImage(path: string, version?: string | number): CoverImageHold {
  const key = coverImageKey(path, version);
  let entry = entries.get(key);
  if (entry && entry.validUntil <= Date.now()) {
    // The URL is about to stop working: new holders get a new lookup; old holders keep theirs.
    entries.delete(key);
    entry = undefined;
  }
  if (!entry) {
    const controller = new AbortController();
    const created: Entry = {
      holders: 0,
      controller,
      validUntil: Number.POSITIVE_INFINITY,
      promise: getData<CoverImageUrlAnswer>(path.replace(/^\/+/, ''), controller.signal)
        .then((answer) => {
          const expires = Date.parse(answer.expiresAt);
          created.validUntil = Number.isNaN(expires) ? Date.now() : expires - EXPIRY_MARGIN_MS;
          return answer.url;
        })
        .catch((error: unknown) => {
          if (entries.get(key) === created) entries.delete(key);
          if (!controller.signal.aborted) {
            logger.error('[CoverImage] could not look up the uploaded cover', { error });
          }
          throw error;
        }),
    };
    entries.set(key, created);
    entry = created;
  }
  entry.holders += 1;
  const held = entry;
  let released = false;
  return {
    promise: held.promise,
    release: () => {
      if (released) return;
      released = true;
      held.holders -= 1;
      if (held.holders > 0) return;
      if (entries.get(key) === held) entries.delete(key);
      held.controller.abort();
    },
  };
}
