/**
 * ObjectTags Component
 *
 * Displays detected objects as a tag cloud with confidence scores.
 *
 * @requirements 10.4
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import type { DetectedObject } from '../../types';

export interface ObjectTagsProps {
  /** Detected objects */
  objects: DetectedObject[];
  /** Optional className for additional styling */
  className?: string;
}

/**
 * Get color class based on confidence level
 */
function getConfidenceColor(confidence: number): string {
  if (confidence >= 0.9) {
    return 'bg-status-success-bg text-status-success-text';
  }
  if (confidence >= 0.7) {
    return 'bg-primary/20 text-primary';
  }
  if (confidence >= 0.5) {
    return 'bg-status-warning-bg text-status-warning-text';
  }
  return 'bg-surface text-text-secondary';
}

/**
 * Get size class based on confidence (higher confidence = larger tag)
 */
function getConfidenceSize(confidence: number): string {
  if (confidence >= 0.9) {
    return 'text-sm px-3 py-1.5';
  }
  if (confidence >= 0.7) {
    return 'text-sm px-2.5 py-1';
  }
  return 'text-xs px-2 py-0.5';
}

export function ObjectTags({ objects, className }: ObjectTagsProps) {
  const { t } = useI18n('assets');

  if (objects.length === 0) {
    return <p className="text-sm italic text-text-secondary">{t('AI.NO_OBJECTS')}</p>;
  }

  // Sort by confidence (highest first)
  const sortedObjects = [...objects].sort((a, b) => b.confidence - a.confidence);

  return (
    <div className={clsx('flex flex-wrap gap-2', className)}>
      {sortedObjects.map((obj, index) => (
        <div
          key={`${obj.label}-${index}`}
          className={clsx(
            'rounded-full font-medium',
            'transition-transform duration-150 hover:scale-105',
            getConfidenceColor(obj.confidence),
            getConfidenceSize(obj.confidence)
          )}
          title={`${obj.label}: ${Math.round(obj.confidence * 100)}% confidence${
            obj.timestamps.length > 0
              ? ` (appears at ${obj.timestamps.length} timestamp${obj.timestamps.length > 1 ? 's' : ''})`
              : ''
          }`}
        >
          <span>{obj.label}</span>
          <span className="ml-1 opacity-60">{Math.round(obj.confidence * 100)}%</span>
        </div>
      ))}
    </div>
  );
}
