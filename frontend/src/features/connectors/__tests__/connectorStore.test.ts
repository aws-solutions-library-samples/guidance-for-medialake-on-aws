/**
 * Connector Store Tests
 *
 * Tests for the Zustand connector UI store.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import {
  useSelectedConnectorId,
  useIsCreateModalOpen,
  useIsEditModalOpen,
  useIsDeleteModalOpen,
  useActiveTab,
  useConnectorActions,
} from '../store';

describe('Connector Store', () => {
  // Reset store state between tests by calling actions
  beforeEach(() => {
    const { result } = renderHook(() => useConnectorActions());
    act(() => {
      result.current.selectConnector(null);
      result.current.closeCreateModal();
      result.current.closeEditModal();
      result.current.closeDeleteModal();
      result.current.closeDlqDetail();
      result.current.setActiveTab('overview');
    });
  });

  describe('selectConnector', () => {
    it('should set selected connector ID', () => {
      const { result: actions } = renderHook(() => useConnectorActions());
      const { result: selected } = renderHook(() => useSelectedConnectorId());

      act(() => {
        actions.current.selectConnector('conn-123');
      });

      expect(selected.current).toBe('conn-123');
    });

    it('should clear selected connector ID', () => {
      const { result: actions } = renderHook(() => useConnectorActions());
      const { result: selected } = renderHook(() => useSelectedConnectorId());

      act(() => {
        actions.current.selectConnector('conn-123');
      });
      act(() => {
        actions.current.selectConnector(null);
      });

      expect(selected.current).toBeNull();
    });
  });

  describe('create modal', () => {
    it('should open and close create modal', () => {
      const { result: actions } = renderHook(() => useConnectorActions());
      const { result: isOpen } = renderHook(() => useIsCreateModalOpen());

      expect(isOpen.current).toBe(false);

      act(() => {
        actions.current.openCreateModal();
      });
      expect(isOpen.current).toBe(true);

      act(() => {
        actions.current.closeCreateModal();
      });
      expect(isOpen.current).toBe(false);
    });
  });

  describe('edit modal', () => {
    it('should open edit modal with connector ID', () => {
      const { result: actions } = renderHook(() => useConnectorActions());
      const { result: isOpen } = renderHook(() => useIsEditModalOpen());
      const { result: selected } = renderHook(() => useSelectedConnectorId());

      act(() => {
        actions.current.openEditModal('conn-456');
      });

      expect(isOpen.current).toBe(true);
      expect(selected.current).toBe('conn-456');
    });
  });

  describe('delete modal', () => {
    it('should open delete modal with connector ID', () => {
      const { result: actions } = renderHook(() => useConnectorActions());
      const { result: isOpen } = renderHook(() => useIsDeleteModalOpen());
      const { result: selected } = renderHook(() => useSelectedConnectorId());

      act(() => {
        actions.current.openDeleteModal('conn-789');
      });

      expect(isOpen.current).toBe(true);
      expect(selected.current).toBe('conn-789');
    });
  });

  describe('active tab', () => {
    it('should default to overview', () => {
      const { result } = renderHook(() => useActiveTab());
      expect(result.current).toBe('overview');
    });

    it('should switch tabs', () => {
      const { result: actions } = renderHook(() => useConnectorActions());
      const { result: tab } = renderHook(() => useActiveTab());

      act(() => {
        actions.current.setActiveTab('dlq');
      });
      expect(tab.current).toBe('dlq');

      act(() => {
        actions.current.setActiveTab('sync');
      });
      expect(tab.current).toBe('sync');
    });
  });
});
