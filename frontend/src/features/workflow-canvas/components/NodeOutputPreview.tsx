/**
 * NodeOutputPreview — Renders node outputs as previews on the canvas.
 *
 * Driven by output handle types and artifacts:
 * - Image: thumbnail preview (signed URL)
 * - Video: first frame (signed URL, muted/no-controls <video>)
 * - Text: snippet (first 200 chars)
 * - Structured data: JSON summary (key count + sample keys)
 *
 * Used in BOTH test runs (live) and historical execution replay.
 * Preview delivery uses execution-scoped signed paths (never public URLs).
 * A missing/retention-expired artifact renders the honest `unavailable`
 * state — never a broken image.
 */

import { memo } from 'react';
import { Image, FileText, Braces, Film, AudioLines, EyeOff } from 'lucide-react';
import { Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';

export type PreviewType = 'image' | 'video' | 'audio' | 'text' | 'structured' | 'unknown';

interface NodeOutputPreviewProps {
  type: PreviewType;
  data?: string | Record<string, unknown>;
  artifactUrl?: string;
  isLoading?: boolean;
  /** Honest absence state — artifact missing or no longer retained. */
  isUnavailable?: boolean;
  maxHeight?: number;
}

export const NodeOutputPreview = memo(
  ({
    type,
    data,
    artifactUrl,
    isLoading,
    isUnavailable,
    maxHeight = 120,
  }: NodeOutputPreviewProps) => {
    const { t } = useI18n('workflows');

    if (isLoading) {
      return (
        <div
          className="flex items-center justify-center gap-2 p-3"
          style={{ maxHeight }}
          role="status"
        >
          <Spinner size="sm" />
          <span className="text-[10px] text-text-secondary">{t('CANVAS.PREVIEW_LOADING')}</span>
        </div>
      );
    }

    if (isUnavailable) {
      return (
        <div className="flex items-center gap-1.5 rounded-lg border border-border bg-[var(--surface-bg)] p-2">
          <EyeOff className="h-3 w-3 shrink-0 text-text-secondary" />
          <span className="text-[10px] italic text-text-secondary">
            {t('CANVAS.PREVIEW_NOT_RETAINED')}
          </span>
        </div>
      );
    }

    if (!data && !artifactUrl) {
      return null;
    }

    return (
      <div
        className="overflow-hidden rounded-lg border border-border bg-[var(--surface-bg)]"
        style={{ maxHeight }}
      >
        {type === 'image' && artifactUrl && (
          <ImagePreview url={artifactUrl} maxHeight={maxHeight} />
        )}
        {type === 'video' && artifactUrl && (
          <VideoPreview url={artifactUrl} maxHeight={maxHeight} label={t('CANVAS.PREVIEW_VIDEO')} />
        )}
        {type === 'audio' && artifactUrl && (
          <AudioPreview url={artifactUrl} label={t('CANVAS.PREVIEW_AUDIO')} />
        )}
        {type === 'text' && typeof data === 'string' && <TextPreview text={data} />}
        {type === 'structured' && typeof data === 'object' && data !== null && (
          <StructuredPreview data={data} />
        )}
        {type === 'unknown' && (
          <div className="p-2 text-xs italic text-text-secondary">
            {t('CANVAS.PREVIEW_UNAVAILABLE')}
          </div>
        )}
      </div>
    );
  }
);

NodeOutputPreview.displayName = 'NodeOutputPreview';

// Sub-components

const ImagePreview = memo(({ url, maxHeight }: { url: string; maxHeight: number }) => (
  <div className="relative w-full" style={{ maxHeight }}>
    <img
      src={url}
      alt=""
      className="h-full w-full rounded object-cover"
      style={{ maxHeight }}
      loading="lazy"
      draggable={false}
    />
    <div className="absolute right-1 top-1">
      <Image className="h-3 w-3 text-white/80 drop-shadow" />
    </div>
  </div>
));
ImagePreview.displayName = 'ImagePreview';

const VideoPreview = memo(
  ({ url, maxHeight, label }: { url: string; maxHeight: number; label: string }) => (
    <div className="relative w-full" style={{ maxHeight }}>
      {/* First frame only: preload metadata, no controls, muted. */}
      <video
        src={url}
        className="h-full w-full rounded object-cover"
        style={{ maxHeight }}
        preload="metadata"
        muted
        playsInline
      />
      <div className="absolute bottom-1 left-1 flex items-center gap-1 rounded bg-surface/80 px-1 text-[10px] text-text-secondary">
        <Film className="h-2.5 w-2.5" />
        {label}
      </div>
    </div>
  )
);
VideoPreview.displayName = 'VideoPreview';

/**
 * Audio has no frame to show, so unlike video this renders a real playable
 * control rather than a still. Without it an audio-producing node showed
 * nothing at all on the canvas.
 */
const AudioPreview = memo(({ url, label }: { url: string; label: string }) => (
  <div className="space-y-1 p-2">
    <div className="flex items-center gap-1.5">
      <AudioLines className="h-3 w-3 shrink-0 text-text-secondary" aria-hidden="true" />
      <span className="text-[10px] text-text-secondary">{label}</span>
    </div>
    <audio src={url} controls preload="metadata" className="w-full">
      <track kind="captions" />
    </audio>
  </div>
));
AudioPreview.displayName = 'AudioPreview';

const TextPreview = memo(({ text }: { text: string }) => {
  const snippet = text.length > 200 ? `${text.slice(0, 200)}…` : text;
  return (
    <div className="flex items-start gap-1.5 p-2">
      <FileText className="mt-0.5 h-3 w-3 shrink-0 text-text-secondary" />
      <p className="whitespace-pre-wrap text-xs leading-relaxed text-text">{snippet}</p>
    </div>
  );
});
TextPreview.displayName = 'TextPreview';

const StructuredPreview = memo(({ data }: { data: Record<string, unknown> }) => {
  const { t } = useI18n('workflows');
  const keys = Object.keys(data);
  const sampleKeys = keys.slice(0, 4);
  return (
    <div className="space-y-1 p-2">
      <div className="flex items-center gap-1.5">
        <Braces className="h-3 w-3 text-text-secondary" />
        <span className="text-[10px] text-text-secondary">
          {t('CANVAS.PREVIEW_FIELDS', { count: keys.length })}
        </span>
      </div>
      <div className="flex flex-wrap gap-1">
        {sampleKeys.map((key) => (
          <span key={key} className="rounded bg-primary/10 px-1.5 py-0.5 text-[10px] text-primary">
            {key}
          </span>
        ))}
        {keys.length > 4 && (
          <span className="text-[10px] text-text-secondary">{`+${keys.length - 4}`}</span>
        )}
      </div>
    </div>
  );
});
StructuredPreview.displayName = 'StructuredPreview';
