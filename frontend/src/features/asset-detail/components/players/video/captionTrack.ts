import { managedObjectKey } from '../../../api/playback';
import type { AssetRepresentation } from '../../../types/asset.types';

export interface CaptionLocationCandidate {
  uri: string;
  language: string;
}

function captionLanguage(technical: Record<string, unknown> | undefined): string {
  const raw = typeof technical?.language === 'string' ? technical.language.trim() : '';
  if (!raw) return 'und';
  try {
    return Intl.getCanonicalLocales(raw)[0] ?? 'und';
  } catch {
    return 'und';
  }
}

/**
 * Select one current caption file without asking the backend to resolve a purpose.
 * IDs are the tie-breakers so response ordering cannot change which registered file plays.
 */
export function selectCaptionLocation(
  representations: AssetRepresentation[] | undefined
): CaptionLocationCandidate | undefined {
  const candidates = (representations ?? []).flatMap((representation) => {
    if (!representation.purposes.includes('text/caption')) return [];
    const language = captionLanguage(representation.technical);
    return (representation.components ?? []).flatMap((component) => {
      if (component.format?.toLowerCase() !== 'vtt') return [];
      return component.locations
        .filter(
          (location) =>
            location.origin === 'managed' &&
            location.storageStatus === 'available' &&
            Boolean(managedObjectKey(location.uri))
        )
        .map((location) => ({
          uri: location.uri as string,
          language,
          order: `${representation.representationId}\u0000${component.componentId}\u0000${location.locationId}`,
        }));
    });
  });
  candidates.sort((left, right) =>
    left.order < right.order ? -1 : left.order > right.order ? 1 : 0
  );
  const selected = candidates[0];
  return selected ? { uri: selected.uri, language: selected.language } : undefined;
}
