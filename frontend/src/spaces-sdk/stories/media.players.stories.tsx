/**
 * Spaces SDK, media: the video and audio players and the player hook.
 *
 * These stories play a public sample file, so they need network access in the browser. With
 * no network the players show their own error state, which is also worth seeing.
 */
import type { Meta, StoryObj } from '@storybook/react';
import {
  OmakaseAudioPlayer,
  OmakaseVideoPlayer,
  useOmakasePlayer,
} from '@medialake/spaces-sdk/media';
import type { Asset } from '@/features/asset-detail/types/asset.types';
import { StoryHost } from './StoryHost';
import { MODES } from './modes';

const meta: Meta<typeof OmakaseVideoPlayer> = {
  title: 'Spaces SDK/Media/Players',
  component: OmakaseVideoPlayer,
  subcomponents: { OmakaseAudioPlayer } as never,
  tags: ['autodocs'],
  parameters: { layout: 'padded' },
};
export default meta;
type Story = StoryObj<typeof OmakaseVideoPlayer>;

const SAMPLE_VIDEO = 'https://storage.googleapis.com/gtv-videos-bucket/sample/BigBuckBunny.mp4';
const SAMPLE_AUDIO = 'https://interactive-examples.mdn.mozilla.net/media/cc0-audio/t-rex-roar.mp3';

const asset = (id: string, type: 'video' | 'audio', url: string) =>
  ({
    assetId: id,
    name: `Sample ${type}`,
    type,
    status: 'active',
    size: 0,
    url,
  }) as unknown as Asset;

/** The hook on its own: it fills a container element and reports its state. */
function HookDemo() {
  const { containerRef, isReady, isLoading, error } = useOmakasePlayer({
    url: SAMPLE_VIDEO,
    playerId: 'sdk-story-hook-player',
    theme: 'default',
  });
  return (
    <div className="flex flex-col gap-2">
      <div ref={containerRef} id="sdk-story-hook-player" className="aspect-video w-full max-w-xl" />
      <p className="text-xs text-[var(--color-text-secondary)]">
        {error ? `Error: ${error}` : isReady ? 'Ready' : isLoading ? 'Loading' : 'Idle'}
      </p>
    </div>
  );
}

function Demo() {
  return (
    <StoryHost>
      <div className="flex max-w-xl flex-col gap-6">
        <div className="aspect-video w-full">
          <OmakaseVideoPlayer asset={asset('story-video', 'video', SAMPLE_VIDEO)} embedded />
        </div>
        <div className="h-24 w-full">
          <OmakaseAudioPlayer asset={asset('story-audio', 'audio', SAMPLE_AUDIO)} embedded />
        </div>
        <HookDemo />
      </div>
    </StoryHost>
  );
}

export const Overview: Story = { render: () => <Demo /> };
export const DarkGlass: Story = { render: () => <Demo />, globals: MODES.DarkGlass };
export const DarkSolid: Story = { render: () => <Demo />, globals: MODES.DarkSolid };
export const LightGlass: Story = { render: () => <Demo />, globals: MODES.LightGlass };
export const LightSolid: Story = { render: () => <Demo />, globals: MODES.LightSolid };
