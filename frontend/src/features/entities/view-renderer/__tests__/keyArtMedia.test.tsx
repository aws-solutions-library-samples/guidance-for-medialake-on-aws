/**
 * KeyArt's typed-art state — the detail-page header playing its primary video.
 *
 * The image/monogram states have their coverage in header.test.tsx; what this
 * file pins is the third fill: PLAYABLE art routes the frame's content through
 * the shared card media registry (poster + pooled player) while everything
 * around it — the gradient, the frame, the "✎ Change key art" chip — stays
 * exactly as it was. And the demotions: non-playable art and playable art
 * without an asset id must render the classic states, never an unarmed player.
 *
 * `MediaRenderer` is stubbed to a prop recorder — the registry's renderers
 * have their own suites; what matters here is the dispatch and the projection.
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));

const rendered = vi.hoisted(() => ({ current: null as Record<string, unknown> | null }));
vi.mock('@/shared/components/cards/media/MediaRenderer', () => ({
  MediaRenderer: (props: Record<string, unknown>) => {
    rendered.current = props;
    return <div data-testid="media-renderer-stub" />;
  },
}));

import { KeyArt } from '../KeyArt';

function subject(overrides: Record<string, unknown> = {}) {
  return render(
    <KeyArt
      src="/media/thumb/t/a-9/320.webp"
      monogram="AL"
      slug="person"
      title="Ada Lovelace"
      aspectClass="aspect-[4/5]"
      canChange={false}
      {...overrides}
    />
  );
}

describe('KeyArt typed art', () => {
  it('playable art renders the registry fill and reports the media state', () => {
    subject({ art: { kind: 'video', assetId: 'a-9' } });

    expect(screen.getByTestId('entity-view-key-art')).toHaveAttribute(
      'data-key-art-state',
      'media'
    );
    expect(screen.getByTestId('entity-view-key-art-media')).toBeInTheDocument();
    const data = rendered.current?.data as Record<string, unknown>;
    expect(data.id).toBe('a-9'); // the lazy playback-resolve target
    expect(data.type).toBe('video');
    expect(data.thumbnail).toBe('/media/thumb/t/a-9/320.webp'); // the poster
    expect(data.mediaUrl).toBeUndefined(); // resolve stays the source of truth
  });

  it('keeps the Change-key-art chip above playable art', () => {
    subject({ art: { kind: 'video', assetId: 'a-9' }, canChange: true, onChangeKeyArt: vi.fn() });

    expect(screen.getByTestId('entity-view-key-art-change')).toBeInTheDocument();
    expect(screen.getByTestId('entity-view-key-art-media')).toBeInTheDocument();
  });

  it('image art renders the classic image state — no registry, no player', () => {
    subject({ art: { kind: 'image', assetId: null } });

    expect(screen.getByTestId('entity-view-key-art')).toHaveAttribute(
      'data-key-art-state',
      'image'
    );
    expect(screen.queryByTestId('media-renderer-stub')).not.toBeInTheDocument();
  });

  it('playable kind WITHOUT an asset id demotes to the image state', () => {
    subject({ art: { kind: 'video', assetId: null } });

    expect(screen.getByTestId('entity-view-key-art')).toHaveAttribute(
      'data-key-art-state',
      'image'
    );
  });

  it('omitting art entirely is the classic three-state component', () => {
    subject({ src: null });

    expect(screen.getByTestId('entity-view-key-art')).toHaveAttribute(
      'data-key-art-state',
      'monogram'
    );
  });
});
