/**
 * TranscriptView Component
 *
 * Displays a timestamped, scrollable transcript with click-to-seek functionality.
 *
 * @requirements 10.2, 10.3
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import type { TranscriptSegment } from '../../types';

export interface TranscriptViewProps {
  /** Transcript segments */
  segments: TranscriptSegment[];
  /** Current playback time (for highlighting current segment) */
  currentTime?: number;
  /** Callback when a timestamp is clicked */
  onSeek?: (time: number) => void;
  /** Maximum height before scrolling */
  maxHeight?: string;
  /** Optional className for additional styling */
  className?: string;
}

export function TranscriptView({
  segments,
  currentTime = 0,
  onSeek,
  maxHeight = '300px',
  className,
}: TranscriptViewProps) {
  const { t } = useI18n('assets');

  if (segments.length === 0) {
    return <p className="text-sm italic text-text-secondary">{t('AI.NO_TRANSCRIPT')}</p>;
  }

  return (
    <div className={clsx('overflow-y-auto', className)} style={{ maxHeight }}>
      <div className="flex flex-col gap-2">
        {segments.map((segment, index) => {
          const isActive = currentTime >= segment.start && currentTime < segment.end;

          return (
            <div
              key={index}
              className={clsx(
                'flex gap-3 p-2 rounded transition-colors duration-150',
                isActive ? 'bg-primary/20' : 'hover:bg-surface'
              )}
            >
              {/* Timestamp button */}
              <button
                type="button"
                onClick={() => onSeek?.(segment.start)}
                className={clsx(
                  'flex-shrink-0 text-xs font-mono',
                  'text-primary hover:text-primary/80',
                  'focus-visible:outline-none focus-visible:underline'
                )}
                aria-label={`Seek to ${formatTimestamp(segment.start)}`}
              >
                {formatTimestamp(segment.start)}
              </button>

              {/* Content */}
              <div className="flex-1 min-w-0">
                {/* Speaker label */}
                {segment.speaker && (
                  <span className="text-xs font-medium mr-2 text-text-secondary">
                    {segment.speaker}:
                  </span>
                )}

                {/* Text */}
                <span className={clsx('text-sm', isActive ? 'text-text' : 'text-text-secondary')}>
                  {segment.text}
                </span>

                {/* Confidence indicator */}
                {segment.confidence < 0.8 && (
                  <span
                    className="ml-2 text-xs text-status-warning-text"
                    title={`Confidence: ${Math.round(segment.confidence * 100)}%`}
                  >
                    ({Math.round(segment.confidence * 100)}%)
                  </span>
                )}
              </div>
            </div>
          );
        })}
      </div>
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
