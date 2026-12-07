/**
 * The player box follows the shape of the picture actually playing, not only the asset's
 * own media: a 9:16 reframed copy loaded from the Files panel used to play in a 16:9 box,
 * stretched, with its controls pushed out of view.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('../MarkerTimeline', () => ({ MarkerTimeline: () => null }));

import { VideoStage } from '../VideoStage';

afterEach(() => cleanup());

function loadVideo(width: number, height: number) {
  const video = screen.getByTestId('media') as HTMLVideoElement;
  Object.defineProperty(video, 'videoWidth', { value: width, configurable: true });
  Object.defineProperty(video, 'videoHeight', { value: height, configurable: true });
  act(() => {
    fireEvent.loadedMetadata(video);
  });
}

describe('VideoStage player box', () => {
  it('starts at the asset media shape, then takes the loaded file shape', () => {
    render(
      <VideoStage assetId="a1" typeMetadata={{ width: 1280, height: 720 }}>
        <video data-testid="media" />
      </VideoStage>
    );
    const box = screen.getByTestId('player-box');
    // Not measured in jsdom: the box falls back to the aspect-ratio style.
    expect(box.style.aspectRatio).toBe(String(1280 / 720));
    loadVideo(1080, 1920);
    expect(box.style.aspectRatio).toBe('0.5625');
    loadVideo(1280, 720);
    expect(box.style.aspectRatio).toBe(String(Math.round((1280 / 720) * 10000) / 10000));
  });

  it('ignores media that does not know its size yet', () => {
    render(
      <VideoStage assetId="a1" typeMetadata={{ width: 1280, height: 720 }}>
        <video data-testid="media" />
      </VideoStage>
    );
    loadVideo(0, 0);
    expect(screen.getByTestId('player-box').style.aspectRatio).toBe(String(1280 / 720));
  });
});
