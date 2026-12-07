/**
 * AIMetadata Component
 *
 * Displays AI-generated metadata including transcripts, detected objects, and scene descriptions.
 *
 * @requirements 10.1, 10.4, 10.5, 10.6
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import {
  Brain,
  Loader2,
  AlertCircle,
  MessageSquare,
  Eye,
  Film,
  FileText,
  Smile,
} from 'lucide-react';
import { MetadataSection } from '../panels';
import { TranscriptView } from './TranscriptView';
import { ObjectTags } from './ObjectTags';
import type { AIMetadata as AIMetadataType } from '../../types';

export interface AIMetadataProps {
  /** AI metadata object */
  metadata: AIMetadataType;
  /** Callback when a transcript timestamp is clicked */
  onSeek?: (time: number) => void;
  /**
   * Whether to render the transcript section. Defaults to true. Set to false
   * when the transcript is presented in a dedicated view/tab to avoid
   * duplicate rendering.
   */
  showTranscript?: boolean;
  /** Optional className for additional styling */
  className?: string;
}

export function AIMetadata({
  metadata,
  onSeek,
  showTranscript = true,
  className,
}: AIMetadataProps) {
  const { t } = useI18n(['assets', 'common']);
  const { status, estimatedCompletion, transcript, objects, scenes, summary, sentiment } = metadata;

  // Processing state
  if (status === 'pending' || status === 'processing') {
    return (
      <div className={clsx('flex flex-col items-center justify-center py-8 gap-4', className)}>
        <Loader2 className="w-8 h-8 animate-spin text-text-secondary" />
        <div className="text-center">
          <p className="text-sm text-text-secondary">
            {status === 'pending' ? t('AI.QUEUED') : t('AI.IN_PROGRESS')}
          </p>
          {estimatedCompletion && (
            <p className="text-xs text-text-secondary/60 mt-1">
              {t('AI.ESTIMATED_COMPLETION', { time: estimatedCompletion })}
            </p>
          )}
        </div>
      </div>
    );
  }

  // Failed state
  if (status === 'failed') {
    return (
      <div className={clsx('flex flex-col items-center justify-center py-8 gap-4', className)}>
        <AlertCircle className="w-8 h-8 text-status-error-text" />
        <div className="text-center">
          <p className="text-sm text-text-secondary">{t('AI.FAILED')}</p>
          <p className="text-xs text-text-secondary/60 mt-1">{t('AI.TRY_AGAIN_LATER')}</p>
        </div>
      </div>
    );
  }

  // Complete state - show all available metadata
  const hasContent =
    (showTranscript && transcript && transcript.length > 0) ||
    objects ||
    scenes ||
    summary ||
    sentiment;

  if (!hasContent) {
    return (
      <div className={clsx('flex flex-col items-center justify-center py-8 gap-4', className)}>
        <Brain className="w-8 h-8 text-text-secondary/50" />
        <p className="text-sm text-text-secondary">{t('AI.NO_METADATA')}</p>
      </div>
    );
  }

  return (
    <div className={className}>
      {/* Summary */}
      {summary && (
        <MetadataSection
          title={t('AI.SUMMARY')}
          icon={<FileText className="w-4 h-4" />}
          defaultExpanded={true}
        >
          <p className="text-sm text-text-secondary leading-relaxed">{summary}</p>
        </MetadataSection>
      )}

      {/* Sentiment */}
      {sentiment && (
        <MetadataSection
          title={t('AI.SENTIMENT')}
          icon={<Smile className="w-4 h-4" />}
          defaultExpanded={true}
        >
          <div className="flex items-center gap-2">
            <span
              className={clsx(
                'px-2 py-1 rounded-full text-xs font-medium',
                sentiment === 'positive' && 'bg-status-success-bg text-status-success-text',
                sentiment === 'negative' && 'bg-status-error-bg text-status-error-text',
                sentiment === 'neutral' && 'bg-surface text-text-secondary',
                !['positive', 'negative', 'neutral'].includes(sentiment) &&
                  'bg-primary/20 text-primary'
              )}
            >
              {sentiment.charAt(0).toUpperCase() + sentiment.slice(1)}
            </span>
          </div>
        </MetadataSection>
      )}

      {/* Transcript */}
      {showTranscript && transcript && transcript.length > 0 && (
        <MetadataSection
          title={t('AI.TRANSCRIPT')}
          icon={<MessageSquare className="w-4 h-4" />}
          defaultExpanded={true}
        >
          <TranscriptView segments={transcript} onSeek={onSeek} />
        </MetadataSection>
      )}

      {/* Detected Objects */}
      {objects && objects.length > 0 && (
        <MetadataSection
          title={t('AI.DETECTED_OBJECTS')}
          icon={<Eye className="w-4 h-4" />}
          defaultExpanded={true}
        >
          <ObjectTags objects={objects} />
        </MetadataSection>
      )}

      {/* Scene Descriptions */}
      {scenes && scenes.length > 0 && (
        <MetadataSection
          title={t('AI.SCENE_DESCRIPTIONS')}
          icon={<Film className="w-4 h-4" />}
          defaultExpanded={false}
        >
          <div className="flex flex-col gap-3">
            {scenes.map((scene, index) => (
              <div key={index} className="p-2 rounded bg-surface">
                <button
                  type="button"
                  onClick={() => onSeek?.(scene.start)}
                  className={clsx(
                    'text-xs font-mono mb-1',
                    'text-primary hover:text-primary/80',
                    'focus-visible:outline-none focus-visible:underline'
                  )}
                >
                  {formatTimestamp(scene.start)} - {formatTimestamp(scene.end)}
                </button>
                <p className="text-sm text-text-secondary">{scene.description}</p>
                {scene.tags.length > 0 && (
                  <div className="flex flex-wrap gap-1 mt-2">
                    {scene.tags.map((tag, tagIndex) => (
                      <span
                        key={tagIndex}
                        className="px-1.5 py-0.5 rounded text-xs bg-surface text-text-secondary"
                      >
                        {tag}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>
        </MetadataSection>
      )}
    </div>
  );
}

/**
 * Format seconds to MM:SS or HH:MM:SS
 */
function formatTimestamp(seconds: number): string {
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const secs = Math.floor(seconds % 60);

  if (hours > 0) {
    return `${hours}:${minutes.toString().padStart(2, '0')}:${secs.toString().padStart(2, '0')}`;
  }
  return `${minutes}:${secs.toString().padStart(2, '0')}`;
}
