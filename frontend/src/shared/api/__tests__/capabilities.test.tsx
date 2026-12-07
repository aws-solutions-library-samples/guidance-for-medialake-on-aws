/**
 * useEffectiveEditability — capability-resolver tests.
 *
 * Drives the resolver off a mocked effective document (now namespace-grained via
 * the `metadataNamespaces` section) and asserts: per-namespace write gating,
 * the `"*"` wildcard fallback, promote/rollback resolution, the enumerated-key
 * intersection, and deny-by-default on a missing document.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { renderHook } from '@testing-library/react';

let mockData: unknown;
let mockLoading = false;
vi.mock('@tanstack/react-query', () => ({
  useQuery: () => ({ data: mockData, isLoading: mockLoading }),
}));

import { useEffectiveEditability } from '../capabilities';

afterEach(() => {
  mockData = undefined;
  mockLoading = false;
});

interface NsGrant {
  write?: boolean;
  promote?: boolean;
  rollback?: boolean;
}

const docWith = (
  metadataNamespaces: Record<string, NsGrant>,
  assetKeys: Record<string, { editable: boolean }> = {}
) => ({
  resolvableTypes: {
    asset: { kind: 'resourceFamily', keys: assetKeys },
  },
  metadataNamespaces,
});

describe('useEffectiveEditability', () => {
  it('gates write per namespace: grant on ns-a only', () => {
    mockData = docWith({ 'ns-a': { write: true } });
    const { result } = renderHook(() => useEffectiveEditability());
    expect(result.current.canWriteNamespace('ns-a')).toBe(true);
    expect(result.current.canWriteNamespace('ns-b')).toBe(false);
  });

  it('resolves a "*" wildcard grant for any namespace', () => {
    mockData = docWith({ '*': { write: true, promote: true } });
    const { result } = renderHook(() => useEffectiveEditability());
    expect(result.current.canWriteNamespace('anything')).toBe(true);
    expect(result.current.canPromoteNamespace('anything')).toBe(true);
    expect(result.current.canRollbackNamespace('anything')).toBe(false);
  });

  it('prefers an exact namespace entry over the wildcard', () => {
    mockData = docWith({ '*': { write: true }, 'ns-locked': { write: false } });
    const { result } = renderHook(() => useEffectiveEditability());
    expect(result.current.canWriteNamespace('ns-locked')).toBe(false);
    expect(result.current.canWriteNamespace('other')).toBe(true);
  });

  it('resolves promote/rollback independently per namespace', () => {
    mockData = docWith({ 'ns-a': { promote: true } });
    const { result } = renderHook(() => useEffectiveEditability());
    expect(result.current.canPromoteNamespace('ns-a')).toBe(true);
    expect(result.current.canRollbackNamespace('ns-a')).toBe(false);
  });

  it('intersects an enumerated key with the per-namespace write grant', () => {
    // `title` is intrinsically editable; only writable where the namespace grant permits.
    mockData = docWith(
      { 'ns-a': { write: true } },
      { title: { editable: true }, filename: { editable: false } }
    );
    const { result } = renderHook(() => useEffectiveEditability());
    expect(result.current.isFieldEditable('asset', 'ns-a', 'title')).toBe(true);
    // Non-editable key stays locked even with the write grant.
    expect(result.current.isFieldEditable('asset', 'ns-a', 'filename')).toBe(false);
    // Same editable key, but no grant on ns-b → not editable.
    expect(result.current.isFieldEditable('asset', 'ns-b', 'title')).toBe(false);
  });

  it('resolves an un-enumerated field from the namespace write grant alone', () => {
    mockData = docWith({ 'ns-a': { write: true } });
    const { result } = renderHook(() => useEffectiveEditability());
    // `shoot_day` is not a resolvable-type key → follows canWriteNamespace.
    expect(result.current.isFieldEditable('asset', 'ns-a', 'shoot_day')).toBe(true);
    expect(result.current.isFieldEditable('asset', 'ns-b', 'shoot_day')).toBe(false);
  });

  it('denies by default when the document is missing (still loading / miss)', () => {
    mockData = undefined;
    mockLoading = true;
    const { result } = renderHook(() => useEffectiveEditability());
    expect(result.current.isLoading).toBe(true);
    expect(result.current.canWriteNamespace('ns-a')).toBe(false);
    expect(result.current.canPromoteNamespace('ns-a')).toBe(false);
    expect(result.current.canRollbackNamespace('ns-a')).toBe(false);
    expect(result.current.isFieldEditable('asset', 'ns-a', 'title')).toBe(false);
  });

  it('denies by default when metadataNamespaces is empty (grant-less)', () => {
    mockData = docWith({}, { title: { editable: true } });
    const { result } = renderHook(() => useEffectiveEditability());
    expect(result.current.canWriteNamespace('ns-a')).toBe(false);
    expect(result.current.isFieldEditable('asset', 'ns-a', 'title')).toBe(false);
  });
});
