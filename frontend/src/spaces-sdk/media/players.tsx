import { lazy, Suspense, type ComponentProps } from 'react';
import { Spinner } from '@/shared/components/ui/primitives';

/**
 * The two players load on first use. Their files, and the player library behind them, are
 * not part of the media entry point, so a Space that never shows a player does not carry
 * them. Each wrapper has its own fallback, so a Space needs no Suspense of its own.
 *
 * The prop types come from the player files with `import type`, which is erased at build.
 */
type VideoProps = ComponentProps<
  typeof import('@/features/asset-detail/components/players/video/OmakaseVideoPlayer').OmakaseVideoPlayer
>;
type AudioProps = ComponentProps<
  typeof import('@/features/asset-detail/components/players/audio/OmakaseAudioPlayer').OmakaseAudioPlayer
>;

const LazyVideo = lazy(() =>
  import('@/features/asset-detail/components/players/video/OmakaseVideoPlayer').then((m) => ({
    default: m.OmakaseVideoPlayer,
  }))
);
const LazyAudio = lazy(() =>
  import('@/features/asset-detail/components/players/audio/OmakaseAudioPlayer').then((m) => ({
    default: m.OmakaseAudioPlayer,
  }))
);

const fallback = (
  <div className="flex h-full w-full items-center justify-center" aria-busy="true">
    <Spinner size="md" />
  </div>
);

export function OmakaseVideoPlayer(props: VideoProps) {
  return (
    <Suspense fallback={fallback}>
      <LazyVideo {...props} />
    </Suspense>
  );
}

export function OmakaseAudioPlayer(props: AudioProps) {
  return (
    <Suspense fallback={fallback}>
      <LazyAudio {...props} />
    </Suspense>
  );
}
