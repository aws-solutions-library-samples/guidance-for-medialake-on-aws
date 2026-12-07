/**
 * MediaPreviewModal — preview/play a node I/O media artifact.
 *
 * A Dialog hosting a media viewer for image/video/audio — the kinds a browser
 * plays natively. Everything else (PDF, archives, unknown binaries) falls to an
 * "open in a new tab" handoff, which is deliberate: embedding a PDF viewer would
 * mean widening the CSP `frame-src` policy for a format the browser already
 * handles well on its own.
 *
 * ACL-aware: when the subject asset's ACL denies the viewer, it renders a
 * "locked" note instead of the media (the parent gates via canPreviewMedia).
 * Media is loaded only while the modal is open (lazy).
 *
 * Video plays through the shared Omakase engine (`useOmakasePlayer`), the same
 * player the asset-detail surface uses, so playback is consistent everywhere.
 * The module is loaded on demand and the single modal instance unmounts on close,
 * so there is no need for the card-player slot pool here.
 */

import { useI18n } from '@/i18n';
import { Dialog } from '@/shared/components/ui/primitives';
import { useOmakasePlayer } from '@/shared/player';

export interface PreviewMedia {
  url?: string;
  /** 'image' | 'video' | 'audio' — anything else opens in a new tab instead. */
  kind: string;
  label?: string;
}

export interface MediaPreviewModalProps {
  isOpen: boolean;
  onClose: () => void;
  media: PreviewMedia | null;
  /** False when the subject asset's ACL denies preview. */
  allowed?: boolean;
}

export function MediaPreviewModal({
  isOpen,
  onClose,
  media,
  allowed = true,
}: MediaPreviewModalProps) {
  const { t } = useI18n('workflows');

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="xl"
      aria-label={t('PIPELINES.EXECUTIONS.DETAIL.MEDIA_PREVIEW')}
    >
      <div className="p-2" data-testid="media-preview">
        {!allowed || !media?.url ? (
          <p className="py-8 text-center text-sm text-text-secondary" role="note">
            {t('PIPELINES.EXECUTIONS.DETAIL.PREVIEW_LOCKED')}
          </p>
        ) : (
          <MediaView media={media} />
        )}
      </div>
    </Dialog>
  );
}

function MediaView({ media }: { media: PreviewMedia }) {
  const { url, kind, label } = media;
  const alt = label ?? kind;
  switch (kind) {
    case 'image':
      return <img src={url} alt={alt} className="mx-auto max-h-[70vh]" />;
    case 'video':
      return <ModalVideoPlayer url={url ?? ''} label={alt} />;
    case 'audio':
      return <audio src={url} controls className="w-full" data-testid="audio" />;
    default:
      // Not natively playable — hand the file to the browser rather than
      // guessing at an embedded viewer. `rel=noreferrer` keeps the presigned
      // URL out of the Referer header of whatever opens next.
      return (
        <a
          href={url}
          target="_blank"
          rel="noopener noreferrer"
          className="text-primary hover:underline"
          data-testid="download"
        >
          {alt}
        </a>
      );
  }
}

/**
 * ModalVideoPlayer — the node-artifact video preview, played through Omakase.
 *
 * `theme: 'default'` gives the library's full chroming (play/seek/volume/
 * fullscreen), appropriate for a modal the user opened specifically to watch a
 * clip. The module is loaded on demand by `useOmakasePlayer`; the modal mounts one
 * instance and unmounts it on close, so no card-player slot is needed.
 *
 * The outer `data-testid="video"` marks the player surface for the modal's tests
 * and for parity with the other media cases. On a load error it falls back to a
 * download link, matching how a non-playable artifact is handled above.
 */
function ModalVideoPlayer({ url, label }: { url: string; label: string }) {
  const playerId = `pipeline-media-preview-${url}`;
  const { containerRef, error } = useOmakasePlayer({
    url,
    playerId,
    theme: 'default',
    autoPlay: false,
  });

  if (error) {
    return (
      <a
        href={url}
        target="_blank"
        rel="noopener noreferrer"
        className="text-primary hover:underline"
        data-testid="download"
      >
        {label}
      </a>
    );
  }

  return (
    <div className="mx-auto max-h-[70vh] w-full" data-testid="video">
      <div id={playerId} ref={containerRef} className="h-full w-full" aria-label={label} />
    </div>
  );
}
