/**
 * ZoomControls — the keyboard-reachable half of brush-to-zoom.
 *
 * Dragging across a chart is a pointer gesture; these buttons reach every range a
 * drag can: zoom in and out around the centre, step earlier and later by half the
 * span, and reset to the window the zoom started from. While zoomed, the current
 * range is shown as text so the page always says what it is showing — the window
 * buttons alone would show the base window, which is no longer what the charts draw.
 */

import { ChevronLeft, ChevronRight, RotateCcw, ZoomIn, ZoomOut } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { formatDateTime } from '@/shared/utils/format';
import type { ObservabilitySpan } from '../types';
import {
  MAX_RANGE_SECONDS,
  MIN_RANGE_SECONDS,
  endsNow,
  isRange,
  panSpan,
  spanBounds,
  zoomSpan,
} from '../utils/span';

export interface ZoomControlsProps {
  span: ObservabilitySpan;
  onChange: (span: ObservabilitySpan) => void;
  /** Return to the base window. */
  onReset: () => void;
  disabled?: boolean;
}

export function ZoomControls({ span, onChange, onReset, disabled = false }: ZoomControlsProps) {
  const { t } = useI18n('settings');
  const zoomed = isRange(span);
  const { start, end } = spanBounds(span);
  const width = (end - start) / 1000;

  return (
    <div className="flex flex-wrap items-center gap-1">
      {zoomed && (
        // Live so a keyboard user hears the new range after each step.
        <span aria-live="polite" className="mr-1 text-xs tabular-nums text-text-secondary">
          {t('PLATFORM_OBSERVABILITY.ZOOM.RANGE', {
            start: formatDateTime(new Date(start).toISOString()),
            end: formatDateTime(new Date(end).toISOString()),
          })}
        </span>
      )}
      <div role="group" aria-label={t('PLATFORM_OBSERVABILITY.ZOOM.LABEL')} className="flex gap-1">
        <Button
          size="sm"
          variant="ghost"
          onPress={() => onChange(panSpan(span, -0.5))}
          isDisabled={disabled}
          aria-label={t('PLATFORM_OBSERVABILITY.ZOOM.EARLIER')}
        >
          <ChevronLeft aria-hidden="true" className="h-4 w-4" />
        </Button>
        <Button
          size="sm"
          variant="ghost"
          onPress={() => onChange(zoomSpan(span, 0.5))}
          isDisabled={disabled || width <= MIN_RANGE_SECONDS}
          aria-label={t('PLATFORM_OBSERVABILITY.ZOOM.IN')}
        >
          <ZoomIn aria-hidden="true" className="h-4 w-4" />
        </Button>
        <Button
          size="sm"
          variant="ghost"
          onPress={() => onChange(zoomSpan(span, 2))}
          isDisabled={disabled || width >= MAX_RANGE_SECONDS}
          aria-label={t('PLATFORM_OBSERVABILITY.ZOOM.OUT')}
        >
          <ZoomOut aria-hidden="true" className="h-4 w-4" />
        </Button>
        <Button
          size="sm"
          variant="ghost"
          onPress={() => onChange(panSpan(span, 0.5))}
          isDisabled={disabled || endsNow(span)}
          aria-label={t('PLATFORM_OBSERVABILITY.ZOOM.LATER')}
        >
          <ChevronRight aria-hidden="true" className="h-4 w-4" />
        </Button>
        {zoomed && (
          <Button size="sm" variant="outline" onPress={onReset} isDisabled={disabled}>
            <RotateCcw aria-hidden="true" className="mr-1 h-3.5 w-3.5" />
            {t('PLATFORM_OBSERVABILITY.ZOOM.RESET')}
          </Button>
        )}
      </div>
    </div>
  );
}
