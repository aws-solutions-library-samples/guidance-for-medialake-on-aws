/**
 * An uploaded cover is looked up through `collections/{id}/cover/{slot}/image-url`, which needs
 * the caller's credentials and answers a short-lived URL after a read check. The URL goes
 * straight into an `<img src>`: the request to the bucket carries no credentials. Lookups are
 * shared and reference counted (`coverImageCache`).
 */

import { useEffect, useMemo, useState } from 'react';
import { acquireCoverImage, coverImageKey } from './coverImageCache';

export interface CoverImageUrl {
  url: string | null;
  isLoading: boolean;
  isError: boolean;
}

/** One image to load: `id` names it in the result map. */
export interface CoverImageRequest {
  id: string;
  /** As the API sends it (`/collections/...`); the client wants no leading slash. */
  path: string;
  /** Changes when the stored image changes, so a replaced image is fetched again. */
  version?: string | number;
}

const slotOf = (request: CoverImageRequest): string =>
  `${request.id}=${coverImageKey(request.path, request.version)}`;

/**
 * Image URLs for several uploaded covers at once, keyed by request id. An image still loading
 * or failed is absent from the map.
 */
export function useCoverImageUrls(requests: readonly CoverImageRequest[]): Record<string, string> {
  const [urls, setUrls] = useState<Record<string, string>>({});
  // A stable signature: the effect re-runs only when the set of images changes.
  const signature = requests.map(slotOf).join('\n');
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const stable = useMemo(() => requests, [signature]);

  useEffect(() => {
    let live = true;
    const holds = stable.map((request) => {
      const hold = acquireCoverImage(request.path, request.version);
      hold.promise.then(
        (url) => {
          if (live && url) setUrls((prev) => ({ ...prev, [slotOf(request)]: url }));
        },
        () => undefined
      );
      return hold;
    });
    return () => {
      live = false;
      holds.forEach((hold) => hold.release());
    };
  }, [stable]);

  const out: Record<string, string> = {};
  for (const request of stable) {
    const url = urls[slotOf(request)];
    if (url) out[request.id] = url;
  }
  return out;
}

/** `imagePath` as the API sends it (`/collections/...`). */
export function useCoverImageUrl(
  imagePath: string | null | undefined,
  /** Changes when the stored image changes, so a replaced image is fetched again. */
  version?: string | number
): CoverImageUrl {
  const [state, setState] = useState<CoverImageUrl & { key: string | null }>({
    url: null,
    isLoading: false,
    isError: false,
    key: null,
  });
  const key = imagePath ? coverImageKey(imagePath, version) : null;

  useEffect(() => {
    if (!imagePath) return;
    let live = true;
    const hold = acquireCoverImage(imagePath, version);
    hold.promise.then(
      (url) => {
        if (live && url) setState({ url, isLoading: false, isError: false, key });
      },
      () => {
        if (live) setState({ url: null, isLoading: false, isError: true, key });
      }
    );
    return () => {
      live = false;
      hold.release();
    };
  }, [imagePath, version, key]);

  if (!key) return { url: null, isLoading: false, isError: false };
  // A result for an earlier path or version is stale: report loading until the new one lands.
  if (state.key !== key) return { url: null, isLoading: true, isError: false };
  return { url: state.url, isLoading: false, isError: state.isError };
}
