/**
 * TranscriptTab — AI transcript with click-to-seek.
 *
 * Renders the AI transcript segments in a {@link PanelSection}. Each timestamp
 * seeks the player via `onSeek`. The transcript scrolls within a bounded box so
 * long transcripts never exceed the section's reveal height. Shows an empty
 * state when no transcript is available.
 */

import { memo } from 'react';
import { MessageSquare } from 'lucide-react';
import { useI18n } from '@/i18n';
import { PanelSection } from '@/shared/components/panel';
import { TranscriptView } from '../../metadata/TranscriptView';
import type { AIMetadata as AIMetadataType } from '../../../types';

export interface TranscriptTabProps {
  /** AI metadata containing the transcript segments */
  aiMetadata: AIMetadataType;
  /** Callback when a transcript timestamp is clicked */
  onSeek?: (time: number) => void;
  /** Current playback time, used to highlight the active segment */
  currentTime?: number;
  /** Optional className */
  className?: string;
}

export const TranscriptTab = memo(function TranscriptTab({
  aiMetadata,
  onSeek,
  currentTime,
  className,
}: TranscriptTabProps) {
  const { t } = useI18n(['assets']);
  const transcript = aiMetadata.transcript;
  const hasTranscript = !!transcript && transcript.length > 0;

  return (
    <div className={className}>
      <PanelSection
        title={t('DETAIL.TRANSCRIPT')}
        icon={<MessageSquare className="w-4 h-4" />}
        defaultExpanded
        id="transcript-section"
      >
        {hasTranscript ? (
          <TranscriptView
            segments={transcript}
            currentTime={currentTime}
            onSeek={onSeek}
            maxHeight="min(60vh, 1600px)"
          />
        ) : (
          <p className="text-sm italic text-text-secondary py-2">{t('AI.NO_TRANSCRIPT')}</p>
        )}
      </PanelSection>
    </div>
  );
});
