/**
 * Where an asset's filmstrip (the WebVTT that maps each second to a frame image) lives.
 *
 * ONE definition of "resolve the asset's `still/filmstrip` and find its VTT", shared by every
 * surface that draws a frame: search moments, entity art, and the poster of a plain asset
 * card. A second copy of this chain is a second place for the media-cookie race and the
 * VTT-format guard to drift.
 *
 * Absence is NORMAL and expressed as `null`: only pipeline-transcoded video has a filmstrip,
 * so audio, images and anything ingested without a transcode have none.
 */
import { api } from '@/shared/api';

/** The filmstrip purpose, as the resolver names it. */
export const FILMSTRIP_PURPOSE = 'still/filmstrip';

/** The response wrapper, declared locally: `@/shared/api` exports no shared `Envelope`. */
interface Envelope<T> {
  data: T;
}

interface ResolveComponent {
  componentId?: string;
  component_id?: string;
  format?: string;
  location?: { signedUrl?: string; signed_url?: string };
}

interface ResolveData {
  decision?: string;
  primaryComponentId?: string;
  primary_component_id?: string;
  components?: ResolveComponent[];
}

/** `POST assets/resolve` answers 207 with one decision per requested asset. */
interface BatchResolveData {
  results?: ResolveData[];
}

/**
 * The URL of the asset's filmstrip VTT, or `null` when it has none.
 *
 * The index must be the VTT itself: a bare frame-sequence component is a directory of images
 * with no timing, which cannot answer "which frame".
 *
 * Asked through the batch resolver, not `assets/{id}/resolve`: the single route answers a
 * missing filmstrip with 404 `REPRESENTATION_UNAVAILABLE`, which the browser and the global
 * API error log both report as a console error, once per card. A search page of moments
 * from older hours logged ten of them. The batch route answers 207 with the item's own
 * `no_match` decision, so absence stays the quiet, normal answer described above.
 */
export async function resolveFilmstripUrl(assetId: string): Promise<string | null> {
  const resolved = await api.post<Envelope<BatchResolveData>>('assets/resolve', {
    accepts: [FILMSTRIP_PURPOSE],
    sign: true,
    requests: [{ assetId }],
  });
  const data = resolved.data?.results?.[0];
  if (data?.decision !== 'resolved') return null;
  const components = data?.components ?? [];
  const primaryId = data?.primaryComponentId ?? data?.primary_component_id;
  const component =
    components.find((c: ResolveComponent) => (c.componentId ?? c.component_id) === primaryId) ??
    components[0];
  const url = component?.location?.signedUrl ?? component?.location?.signed_url ?? '';
  if (!url || (component?.format ?? '').toLowerCase() !== 'vtt') return null;
  return url;
}
