/**
 * usePermissionMatrix — permit-only authoring.
 *
 * Drives the REAL hook (no re-implementation): a capability toggled OFF must be
 * OMITTED from the save payload, never sent as `{key: false}`. A stored `false`
 * is a deny that the resolution worker subtracts — the permit-only contract
 * requires absence, not a false effect.
 */

import { act, renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { usePermissionMatrix } from '../usePermissionMatrix';

describe('usePermissionMatrix — permit-only payloads', () => {
  it('omits a de-selected capability from getDirtyPermissions (never sends false)', () => {
    const { result } = renderHook(() =>
      usePermissionMatrix({ initialPermissions: { 'assets:read': true } })
    );

    // Toggle the granted capability OFF.
    act(() => result.current.toggle('assets', 'read'));

    const dirty = result.current.getDirtyPermissions();
    // The de-selected key is omitted entirely — not present as false.
    expect(dirty).not.toHaveProperty('assets:read');
    expect(Object.values(dirty)).not.toContain(false);
  });

  it('emits only true for a newly-granted capability', () => {
    const { result } = renderHook(() => usePermissionMatrix({ initialPermissions: {} }));

    act(() => result.current.toggle('assets', 'read'));

    expect(result.current.getDirtyPermissions()).toEqual({ 'assets:read': true });
  });

  it('getGrantedPermissions returns only true keys (full permit-only replace)', () => {
    const { result } = renderHook(() =>
      usePermissionMatrix({
        initialPermissions: { 'assets:read': true, 'assets:create': true },
      })
    );

    // De-select one capability.
    act(() => result.current.toggle('assets', 'create'));

    const granted = result.current.getGrantedPermissions();
    expect(granted).toEqual({ 'assets:read': true });
    // No false values anywhere in the payload.
    expect(Object.values(granted).every((v) => v === true)).toBe(true);
  });

  it('never carries a false value even when a legacy false is in the initial map', () => {
    // A permission set authored before the permit-only gate could carry a false.
    const { result } = renderHook(() =>
      usePermissionMatrix({
        initialPermissions: { 'assets:read': true, 'assets:delete': false },
      })
    );

    const granted = result.current.getGrantedPermissions();
    expect(granted).toEqual({ 'assets:read': true });
    expect(granted).not.toHaveProperty('assets:delete');
  });
});
