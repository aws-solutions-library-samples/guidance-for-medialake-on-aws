/**
 * The header picture of a person: which picture, and that it is never stretched.
 *
 * The order for a person is
 *
 *   (a) the portrait somebody chose (key art, or a primary asset set by hand),
 *   (b) the person's own stored face crop, when the reader may read faces,
 *   (c) no picture: the initials.
 *
 * A frame of some programme the person appears in is none of these. The backend no longer
 * assigns a person a primary asset on its own (`domain/primary_asset.py`), so the only art
 * that reaches `entity.thumbnail` for a person is a chosen one; this file pins the three
 * rungs on the client and the "crop, never stretch" rule on the picture.
 */

import { render, renderHook, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockUseEntityFaces = vi.fn();
const mockSigned = vi.fn();

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('../../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api')>();
  return { ...actual, useEntityFaces: (id?: string) => mockUseEntityFaces(id) };
});
vi.mock('@/features/asset-detail/api/playback', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/features/asset-detail/api/playback')>();
  return { ...actual, useSignedMediaKey: (key?: string) => mockSigned(key) };
});
vi.mock('@/shared/api/capabilities', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api/capabilities')>();
  return { ...actual, useEffectiveEditability: () => ({ canWriteNamespace: () => false }) };
});
vi.mock('../identity', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../identity')>();
  return {
    ...actual,
    useEntityIdentity: (slug: string) => ({
      slug,
      label: slug,
      presentation: null,
      sourceSchemaId: null,
    }),
  };
});

import { KeyArt } from '../KeyArt';
import { useHeaderModel } from '../useHeaderModel';
import type { Entity } from '../../types';

const FACE_URL = 'https://media.test/face-crop.jpg';
const CHOSEN_URL = 'https://media.test/chosen-portrait.jpg';

function entity(overrides: Partial<Entity> = {}): Entity {
  return {
    id: 'e-1',
    entityTypeId: 'person',
    name: 'Mark Twain',
    ...overrides,
  } as Entity;
}

function model(e: Entity | undefined) {
  return renderHook(() => useHeaderModel(e, undefined, null)).result.current;
}

beforeEach(() => {
  vi.clearAllMocks();
  mockUseEntityFaces.mockReturnValue({ data: undefined });
  mockSigned.mockReturnValue({ data: undefined });
});

describe('the header picture of a person', () => {
  it('(a) shows the portrait somebody chose, and does not even look for a face', () => {
    const m = model(entity({ thumbnail: CHOSEN_URL }));

    expect(m.thumbnail).toBe(CHOSEN_URL);
    expect(m.faceArt).toBeNull();
    // The faces read is disabled (no id) while a chosen picture exists.
    expect(mockUseEntityFaces).toHaveBeenCalledWith(undefined);
  });

  it('(b) falls back to their own face crop when nothing was chosen', () => {
    mockUseEntityFaces.mockReturnValue({ data: { items: [{ cropKey: 'tenants/t/faces/c.jpg' }] } });
    mockSigned.mockImplementation((key?: string) => ({ data: key ? FACE_URL : undefined }));

    const m = model(entity());

    expect(mockUseEntityFaces).toHaveBeenCalledWith('e-1');
    expect(m.thumbnail).toBeNull();
    expect(m.faceArt).toBe(FACE_URL);
  });

  it('(b) is skipped for a reader who may not read faces: no crop, so the initials', () => {
    // `useEntityFaces` is a disabled query without `entities.faces:read` and returns no data.
    mockUseEntityFaces.mockReturnValue({ data: undefined });

    const m = model(entity());

    expect(m.thumbnail).toBeNull();
    expect(m.faceArt).toBeNull();
    expect(m.monogram).toBe('MT');
  });

  it('(c) shows the initials when there is neither a chosen picture nor a face', () => {
    mockUseEntityFaces.mockReturnValue({ data: { items: [] } });

    const m = model(entity());

    expect(m.thumbnail).toBeNull();
    expect(m.faceArt).toBeNull();
    expect(m.monogram).toBe('MT');
  });

  it('never looks up faces for a type that is not a person', () => {
    const m = model(entity({ entityTypeId: 'organization', name: 'Example News' }));

    expect(mockUseEntityFaces).toHaveBeenCalledWith(undefined);
    expect(m.faceArt).toBeNull();
  });
});

describe('a picture is cropped to its box, never stretched', () => {
  function art(slug: string, imageFit?: 'cover' | 'contain') {
    render(
      <KeyArt
        src="https://media.test/p.jpg"
        monogram="MT"
        slug={slug}
        title="Mark Twain"
        aspectClass="aspect-[4/5]"
        imageFit={imageFit}
        canChange={false}
      />
    );
    return screen.getByTestId('entity-view-key-art-image');
  }

  it('keeps the picture ratio (object-cover) and fills the box without a fixed size', () => {
    const img = art('person');
    expect(img).toHaveClass('size-full', 'object-cover');
    expect(img.className).not.toMatch(/object-fill|object-scale-down|\bw-\[|\bh-\[/);
  });

  it('anchors a person at the top centre, where the face is', () => {
    expect(art('person')).toHaveClass('object-top');
  });

  it('leaves other types centred', () => {
    expect(art('organization')).not.toHaveClass('object-top');
  });

  it('a card that asks for `contain` letterboxes instead of cropping', () => {
    const img = art('person', 'contain');
    expect(img).toHaveClass('object-contain');
    expect(img).not.toHaveClass('object-cover');
  });
});
