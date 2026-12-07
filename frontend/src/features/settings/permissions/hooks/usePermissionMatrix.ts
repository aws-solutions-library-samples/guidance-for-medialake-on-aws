/**
 * Permission Matrix Hook
 *
 * Manages the interactive permission matrix state: toggling individual cells,
 * rows, columns, groups, tracking changes, undo, and dirty state.
 */

import { useState, useCallback, useMemo } from 'react';
import type { PermissionChange } from '../types';
import { ACTION_APPLICABILITY_MATRIX, RESOURCE_GROUPS } from '../constants';
import { formatPermissionString } from '../utils/permissionStringUtils';

interface UsePermissionMatrixOptions {
  initialPermissions: Record<string, boolean>;
}

export function usePermissionMatrix({ initialPermissions }: UsePermissionMatrixOptions) {
  const [permissions, setPermissions] = useState<Record<string, boolean>>({
    ...initialPermissions,
  });
  const [changeHistory, setChangeHistory] = useState<PermissionChange[]>([]);
  const [initialSnapshot, setInitialSnapshot] = useState(initialPermissions);

  // Keep initial snapshot in sync when prop changes (e.g., after save)
  const resetInitial = useCallback((newInitial: Record<string, boolean>) => {
    setInitialSnapshot(newInitial);
    setPermissions({ ...newInitial });
    setChangeHistory([]);
  }, []);

  const isApplicable = useCallback((resource: string, action: string): boolean => {
    const applicable = ACTION_APPLICABILITY_MATRIX[resource];
    return applicable ? applicable.has(action) : false;
  }, []);

  const toggle = useCallback((resource: string, action: string) => {
    const key = formatPermissionString(resource, action);
    setPermissions((prev) => {
      const previousValue = prev[key] ?? false;
      const newValue = !previousValue;
      setChangeHistory((h) => [...h, { resource, action, previousValue, newValue }]);
      return { ...prev, [key]: newValue };
    });
  }, []);

  const toggleRow = useCallback((resource: string, actions: string[], value: boolean) => {
    setPermissions((prev) => {
      const next = { ...prev };
      const changes: PermissionChange[] = [];
      for (const action of actions) {
        const applicable = ACTION_APPLICABILITY_MATRIX[resource];
        if (!applicable?.has(action)) continue;
        const key = formatPermissionString(resource, action);
        const previousValue = next[key] ?? false;
        if (previousValue !== value) {
          changes.push({ resource, action, previousValue, newValue: value });
          next[key] = value;
        }
      }
      if (changes.length > 0) {
        setChangeHistory((h) => [...h, ...changes]);
      }
      return next;
    });
  }, []);

  const toggleColumn = useCallback((action: string, resources: string[], value: boolean) => {
    setPermissions((prev) => {
      const next = { ...prev };
      const changes: PermissionChange[] = [];
      for (const resource of resources) {
        const applicable = ACTION_APPLICABILITY_MATRIX[resource];
        if (!applicable?.has(action)) continue;
        const key = formatPermissionString(resource, action);
        const previousValue = next[key] ?? false;
        if (previousValue !== value) {
          changes.push({ resource, action, previousValue, newValue: value });
          next[key] = value;
        }
      }
      if (changes.length > 0) {
        setChangeHistory((h) => [...h, ...changes]);
      }
      return next;
    });
  }, []);

  const toggleGroup = useCallback((groupId: string, actions: string[], value: boolean) => {
    const group = RESOURCE_GROUPS.find((g) => g.id === groupId);
    if (!group) return;
    setPermissions((prev) => {
      const next = { ...prev };
      const changes: PermissionChange[] = [];
      for (const res of group.resources) {
        for (const action of actions) {
          if (!res.applicableActions.includes(action)) continue;
          const key = formatPermissionString(res.resource, action);
          const previousValue = next[key] ?? false;
          if (previousValue !== value) {
            changes.push({ resource: res.resource, action, previousValue, newValue: value });
            next[key] = value;
          }
        }
      }
      if (changes.length > 0) {
        setChangeHistory((h) => [...h, ...changes]);
      }
      return next;
    });
  }, []);

  const undo = useCallback(() => {
    setChangeHistory((prev) => {
      if (prev.length === 0) return prev;
      const last = prev[prev.length - 1];
      const key = formatPermissionString(last.resource, last.action);
      setPermissions((p) => ({ ...p, [key]: last.previousValue }));
      return prev.slice(0, -1);
    });
  }, []);

  const discard = useCallback(() => {
    setPermissions({ ...initialSnapshot });
    setChangeHistory([]);
  }, [initialSnapshot]);

  const isDirty = useMemo(() => {
    const allKeys = new Set([...Object.keys(initialSnapshot), ...Object.keys(permissions)]);
    for (const key of allKeys) {
      if ((initialSnapshot[key] ?? false) !== (permissions[key] ?? false)) {
        return true;
      }
    }
    return false;
  }, [permissions, initialSnapshot]);

  const changeCount = useMemo(() => {
    const allKeys = new Set([...Object.keys(initialSnapshot), ...Object.keys(permissions)]);
    let count = 0;
    for (const key of allKeys) {
      if ((initialSnapshot[key] ?? false) !== (permissions[key] ?? false)) {
        count++;
      }
    }
    return count;
  }, [permissions, initialSnapshot]);

  // Permit-only contract: a permission set is the set of GRANTED
  // capabilities. A capability toggled OFF is **omitted** from the payload, never
  // sent as ``{key: false}`` — absence means "not granted", and a stored ``false``
  // would be a deny that the resolution worker actively subtracts. Only changed
  // AND currently-granted (true) capabilities are returned.
  const getDirtyPermissions = useCallback((): Record<string, boolean> => {
    const dirty: Record<string, boolean> = {};
    const allKeys = new Set([...Object.keys(initialSnapshot), ...Object.keys(permissions)]);
    for (const key of allKeys) {
      if ((initialSnapshot[key] ?? false) !== (permissions[key] ?? false)) {
        // Only emit grants; de-selected capabilities are omitted (not false).
        if (permissions[key]) {
          dirty[key] = true;
        }
      }
    }
    return dirty;
  }, [permissions, initialSnapshot]);

  // The full permit-only permission map: exactly the currently-granted (true)
  // capabilities. Use this for a full-map replace on save/create so the persisted
  // set never contains a ``false`` entry.
  const getGrantedPermissions = useCallback((): Record<string, boolean> => {
    const granted: Record<string, boolean> = {};
    for (const [key, value] of Object.entries(permissions)) {
      if (value) {
        granted[key] = true;
      }
    }
    return granted;
  }, [permissions]);

  return {
    permissions,
    toggle,
    toggleRow,
    toggleColumn,
    toggleGroup,
    changeHistory,
    undo,
    discard,
    isDirty,
    changeCount,
    getDirtyPermissions,
    getGrantedPermissions,
    isApplicable,
    resetInitial,
  };
}
