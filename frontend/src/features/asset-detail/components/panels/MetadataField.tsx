/**
 * MetadataField Component
 *
 * A read-only field display with copy button.
 * Handles empty values with placeholder and formats duration/file size.
 *
 * @requirements 9.2, 9.4, 9.5, 9.6
 */

import { useState, useCallback, useEffect, useRef } from 'react';
import { clsx } from 'clsx';
import { Copy, Check } from 'lucide-react';
import { logger } from '@/utils/logger';
import { formatDuration, formatFileSize, formatDate } from '../../utils/metadata-formatters';
import { formatNumber } from '@/shared/utils';

export type MetadataFieldType = 'text' | 'duration' | 'fileSize' | 'date' | 'number';

export interface MetadataFieldProps {
  /** Field label */
  label: string;
  /** Field value */
  value: string | number | null | undefined;
  /** Type of field for formatting */
  type?: MetadataFieldType;
  /** Whether to show copy button */
  copyable?: boolean;
  /** Optional className for additional styling */
  className?: string;
  /** Placeholder text for empty values */
  placeholder?: string;
}

/**
 * Format value based on type
 */
function formatValue(value: string | number | null | undefined, type: MetadataFieldType): string {
  if (value === null || value === undefined || value === '') {
    return '';
  }

  switch (type) {
    case 'duration':
      return formatDuration(typeof value === 'number' ? value : parseFloat(String(value)));
    case 'fileSize':
      return formatFileSize(typeof value === 'number' ? value : parseFloat(String(value)));
    case 'date':
      return formatDate(String(value));
    case 'number':
      return typeof value === 'number' ? formatNumber(value) : String(value);
    case 'text':
    default:
      return String(value);
  }
}

export function MetadataField({
  label,
  value,
  type = 'text',
  copyable = false,
  className,
  placeholder = '(Not set)',
}: MetadataFieldProps) {
  const [copied, setCopied] = useState(false);
  const resetTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  // The "Copied" tick reverts on a timer, and the timer used to be fired and
  // forgotten. Copy, then navigate away inside two seconds, and it fired into an
  // unmounted tree — probed: the timer genuinely survives unmount. React 19 dropped
  // the "update on an unmounted component" warning, so nothing said so; it is a
  // silent no-op rather than a visible bug, which is why it needed writing down
  // rather than waiting to be noticed.
  //
  // Cleared on unmount AND re-armed on each copy, because both cases are real: a
  // second copy inside the window would otherwise leave the first timer to clear the
  // tick early, so the affordance would flicker off while still showing "Copied".
  useEffect(
    () => () => {
      if (resetTimer.current !== null) clearTimeout(resetTimer.current);
    },
    []
  );

  const formattedValue = formatValue(value, type);
  const isEmpty = !formattedValue;
  const displayValue = isEmpty ? placeholder : formattedValue;

  const handleCopy = useCallback(async () => {
    if (isEmpty || !formattedValue) return;

    try {
      await navigator.clipboard.writeText(formattedValue);
      setCopied(true);
      if (resetTimer.current !== null) clearTimeout(resetTimer.current);
      resetTimer.current = setTimeout(() => {
        resetTimer.current = null;
        setCopied(false);
      }, 2000);
    } catch (err) {
      logger.warn(`[MetadataField] Failed to copy ${label} to clipboard`, {
        error: err instanceof Error ? err.message : String(err),
      });
    }
  }, [formattedValue, isEmpty, label]);

  return (
    <div
      className={clsx(
        'flex flex-col gap-1 py-2',
        'border-b last:border-b-0 border-border/30',
        className
      )}
    >
      {/* Label */}
      <span className="text-xs font-medium text-text-secondary">{label}</span>

      {/* Value with copy button */}
      <div className="flex items-start gap-2 group">
        <span
          className={clsx(
            'flex-1 text-sm break-all',
            isEmpty ? 'italic text-text-secondary/50' : 'text-text'
          )}
        >
          {displayValue}
        </span>

        {/* Copy button */}
        {copyable && !isEmpty && (
          <button
            type="button"
            onClick={handleCopy}
            aria-label={copied ? 'Copied!' : `Copy ${label}`}
            className={clsx(
              'flex-shrink-0 p-1 rounded',
              'opacity-0 group-hover:opacity-100',
              'transition-opacity duration-150',
              // Colors
              copied ? 'text-success' : 'text-text-secondary hover:text-text',
              // Focus styles
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:opacity-100'
            )}
          >
            {copied ? (
              <Check className="w-4 h-4" aria-hidden="true" />
            ) : (
              <Copy className="w-4 h-4" aria-hidden="true" />
            )}
          </button>
        )}
      </div>
    </div>
  );
}
