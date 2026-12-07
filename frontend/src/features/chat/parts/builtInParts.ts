/** Registers the part cards PartRenderer.tsx owns (major version 1). */
import {
  TextPart,
  AssetPart,
  AssetCollectionPart,
  CitationPart,
  TimelineRangePart,
  SearchResultsPart,
  TranscriptPart,
  ProgressPart,
  ErrorPart,
} from './PartRenderer';
import { registerPart } from './partRegistry';
import { GeneratedMediaPart } from './GeneratedMediaPart';

export function registerBuiltInParts(): void {
  registerPart('text', 1, TextPart);
  registerPart('media.asset', 1, AssetPart);
  registerPart('media.asset.collection', 1, AssetCollectionPart);
  registerPart('media.citation', 1, CitationPart);
  registerPart('media.timeline.range', 1, TimelineRangePart);
  registerPart('media.search.results', 1, SearchResultsPart);
  registerPart('media.transcript', 1, TranscriptPart);
  registerPart('media.progress', 1, ProgressPart);
  registerPart('media.error', 1, ErrorPart);
  registerPart('media.generated', 1, GeneratedMediaPart);
}
