/**
 * AiAnalysisTab — AI-generated analysis.
 *
 * Presents the AI summary, sentiment, detected objects, and scene descriptions
 * (plus queued / processing / failed states) via the shared {@link AIMetadata}
 * renderer. The transcript is intentionally excluded here — it has its own
 * dedicated Transcript tab — so the two do not duplicate.
 */

import { memo } from 'react';
import { AIMetadata } from '../../metadata/AIMetadata';
import type { AIMetadata as AIMetadataType } from '../../../types';

export interface AiAnalysisTabProps {
  /** AI metadata to display */
  aiMetadata: AIMetadataType;
  /** Callback when a timestamp (e.g. a scene) is clicked */
  onSeek?: (time: number) => void;
  /** Optional className */
  className?: string;
}

export const AiAnalysisTab = memo(function AiAnalysisTab({
  aiMetadata,
  onSeek,
  className,
}: AiAnalysisTabProps) {
  return (
    <AIMetadata
      metadata={aiMetadata}
      onSeek={onSeek}
      showTranscript={false}
      className={className}
    />
  );
});
