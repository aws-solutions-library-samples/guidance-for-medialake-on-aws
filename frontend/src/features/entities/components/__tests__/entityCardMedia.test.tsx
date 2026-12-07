/**
 * EntityCardMedia — the entity card's media slot, dispatched by art kind.
 *
 * The kind DECISION is the model's (`entityCardArt`, table-tested beside the
 * model); what this file pins is the dispatch: image art renders KeyArt's
 * three-state image/monogram exactly as before, playable art renders the shared
 * card media registry with the smallest truthful `AssetCardData` projection —
 * asset id as the lazy playback-resolve target, poster as thumbnail, and NO
 * `mediaUrl` (the resolve endpoint stays the one source of playability truth).
 *
 * `MediaRenderer` is stubbed to a prop recorder: the registry's renderers have
 * their own suites, and what matters here is what they are HANDED.
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { EntityCardModel } from '../../model/entityCard';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));

const rendered = vi.hoisted(() => ({ current: null as Record<string, unknown> | null }));
vi.mock('@/shared/components/cards/media/MediaRenderer', () => ({
  MediaRenderer: (props: Record<string, unknown>) => {
    rendered.current = props;
    return <div data-testid="media-renderer-stub" />;
  },
}));

const mapArt = vi.hoisted(() => ({ current: null as Record<string, unknown> | null }));
vi.mock('../StaticMapArt', () => ({
  StaticMapArt: (props: Record<string, unknown>) => {
    mapArt.current = props;
    return <div data-testid="static-map-art-stub" />;
  },
}));

import { EntityCardMedia } from '../EntityCardMedia';

function model(overrides: Partial<EntityCardModel> = {}): EntityCardModel {
  return {
    id: 'ent-1',
    typeSlug: 'person',
    title: 'Ada Lovelace',
    subtitle: null,
    thumbnail: null,
    art: { kind: 'image', assetId: null },
    monogram: 'AL',
    columns: [],
    verification: null,
    ...overrides,
  };
}

describe('EntityCardMedia', () => {
  it('renders KeyArt (monogram state) for image art with no thumbnail', () => {
    render(<EntityCardMedia model={model()} contain />);

    expect(screen.getByTestId('entity-card-media')).toHaveAttribute(
      'data-key-art-state',
      'monogram'
    );
    expect(screen.queryByTestId('media-renderer-stub')).not.toBeInTheDocument();
  });

  it('renders KeyArt (image state) for image art with a thumbnail', () => {
    render(<EntityCardMedia model={model({ thumbnail: '/media/thumb/x.webp' })} contain />);

    expect(screen.getByTestId('entity-card-media')).toHaveAttribute('data-key-art-state', 'image');
  });

  it('routes video art through the registry with the truthful projection', () => {
    render(
      <EntityCardMedia
        model={model({
          thumbnail: '/media/thumb/t/a-9/320.webp',
          art: { kind: 'video', assetId: 'a-9' },
        })}
        contain
      />
    );

    expect(screen.getByTestId('entity-card-media-video')).toBeInTheDocument();
    const data = rendered.current?.data as Record<string, unknown>;
    expect(data.id).toBe('a-9'); // the playback-resolve target
    expect(data.type).toBe('video');
    expect(data.thumbnail).toBe('/media/thumb/t/a-9/320.webp');
    expect(data.filename).toBe('Ada Lovelace');
    // NO mediaUrl: the renderer must take its lazy-resolve path.
    expect(data.mediaUrl).toBeUndefined();
    expect(rendered.current?.thumbnailScale).toBe('fit');
  });

  it('maps contain=false to the fill scale', () => {
    render(
      <EntityCardMedia model={model({ art: { kind: 'video', assetId: 'a-9' } })} contain={false} />
    );

    expect(rendered.current?.thumbnailScale).toBe('fill');
  });

  it('playable kind with a null assetId falls back to KeyArt — never an unarmed player', () => {
    render(<EntityCardMedia model={model({ art: { kind: 'video', assetId: null } })} contain />);

    expect(screen.queryByTestId('media-renderer-stub')).not.toBeInTheDocument();
    expect(screen.getByTestId('entity-card-media')).toBeInTheDocument();
  });

  it('map art renders the static basemap with the monogram as its floor', () => {
    render(
      <EntityCardMedia
        model={model({
          art: { kind: 'map', assetId: null, coordinates: { lat: 48.8566, lon: 2.3522 } },
        })}
        contain
      />
    );

    expect(screen.getByTestId('static-map-art-stub')).toBeInTheDocument();
    expect(mapArt.current?.lat).toBe(48.8566);
    expect(mapArt.current?.lon).toBe(2.3522);
    expect(mapArt.current?.title).toBe('Ada Lovelace');
    // The fallback IS the KeyArt monogram — loading and failure share the floor.
    expect(mapArt.current?.fallback).toBeTruthy();
  });

  it('map kind without coordinates falls back to KeyArt', () => {
    render(<EntityCardMedia model={model({ art: { kind: 'map', assetId: null } })} contain />);

    expect(screen.queryByTestId('static-map-art-stub')).not.toBeInTheDocument();
    expect(screen.getByTestId('entity-card-media')).toBeInTheDocument();
  });
});
