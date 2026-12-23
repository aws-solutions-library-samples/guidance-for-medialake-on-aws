/**
 * The `entities.faces` subject on the client.
 *
 * `GET /entities/{id}/faces` needs `entities.faces:read` at the edge, a grant the built-in
 * Viewer does not hold (stored face templates are biometric data). Without a subject for
 * it the console could not know it must not ask, and every person page logged a 403.
 *
 * Pinned here: the backend → CASL bridge maps the resource (an unmapped one is silently
 * dropped), the mirror does not over-grant from `entities:read`, and a real read of the
 * faces hook makes NO request without the grant.
 */

import { describe, expect, it, vi } from 'vitest';
import { renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { AbilityContext, createAbilityFor } from '../ability';
import { Subjects, SubjectTranslationKeys } from '../constants';
import { useEntityFacePermissions } from '../hooks/useEntityFacePermissions';
import { RESOURCE_TO_SUBJECT, mapBackendPermission } from '../utils/permissionMapping';
import { createUser } from './fixtures';

const mockGet = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get: (url: string) => mockGet(url) } };
});

import { useEntityFaces } from '@/features/entities/api';

function wrapperFor(scopes: string[]) {
  const ability = createAbilityFor(createUser({ scopes }));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <AbilityContext.Provider value={ability}>{children}</AbilityContext.Provider>
    </QueryClientProvider>
  );
}

const VIEWER_SCOPES = ['entities:read', 'entities:list', 'entities.activity:read'];

describe('the backend → CASL bridge', () => {
  it('maps entities.faces, so a grant is not silently dropped', () => {
    expect(RESOURCE_TO_SUBJECT['entities.faces']).toBe('EntityFace');
    expect(mapBackendPermission('entities.faces:read')).toEqual({
      action: 'read',
      subject: 'EntityFace',
    });
  });

  it('gives the subject a translation key', () => {
    expect(SubjectTranslationKeys[Subjects.ENTITY_FACE]).toBe('SUBJECTS.ENTITY_FACE');
  });
});

describe('useEntityFacePermissions', () => {
  const read = (scopes: string[]) =>
    renderHook(() => useEntityFacePermissions(), { wrapper: wrapperFor(scopes) }).result.current
      .canRead;

  it('is false for the Viewer scopes: entities:read does not imply faces', () => {
    expect(read(VIEWER_SCOPES)).toBe(false);
  });

  it('is true with entities.faces:read, and not from entities.faces:attach alone', () => {
    expect(read([...VIEWER_SCOPES, 'entities.faces:read'])).toBe(true);
    expect(read([...VIEWER_SCOPES, 'entities.faces:attach'])).toBe(false);
  });

  it('is true for a tenant super-admin', () => {
    expect(read(['*:*'])).toBe(true);
  });
});

describe('useEntityFaces', () => {
  it('makes no request without entities.faces:read', () => {
    mockGet.mockReset();
    renderHook(() => useEntityFaces('e-1'), { wrapper: wrapperFor(VIEWER_SCOPES) });
    expect(mockGet).not.toHaveBeenCalled();
  });

  it('asks for the faces with entities.faces:read', async () => {
    mockGet.mockReset();
    mockGet.mockResolvedValue({ data: { entityId: 'e-1', items: [] } });
    const { result } = renderHook(() => useEntityFaces('e-1'), {
      wrapper: wrapperFor([...VIEWER_SCOPES, 'entities.faces:read']),
    });
    await vi.waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGet).toHaveBeenCalledExactlyOnceWith('entities/e-1/faces');
  });
});
