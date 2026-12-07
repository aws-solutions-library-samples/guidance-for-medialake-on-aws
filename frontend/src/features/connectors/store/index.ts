/**
 * Connector UI Store (Zustand)
 *
 * Client-side state for connector management UI.
 * Never export the store directly — only atomic selectors + useActions.
 */

import { create } from 'zustand';
import { subscribeWithSelector } from 'zustand/middleware';

interface ConnectorUIState {
  selectedConnectorId: string | null;
  isCreateModalOpen: boolean;
  isEditModalOpen: boolean;
  isDeleteModalOpen: boolean;
  isDlqDetailOpen: boolean;
  selectedDlqEventId: string | null;
  activeTab: 'overview' | 'sync' | 'dlq' | 'version' | 'settings';

  actions: {
    selectConnector: (id: string | null) => void;
    openCreateModal: () => void;
    closeCreateModal: () => void;
    openEditModal: (id: string) => void;
    closeEditModal: () => void;
    openDeleteModal: (id: string) => void;
    closeDeleteModal: () => void;
    openDlqDetail: (eventId: string) => void;
    closeDlqDetail: () => void;
    setActiveTab: (tab: ConnectorUIState['activeTab']) => void;
  };
}

const useConnectorStoreInternal = create<ConnectorUIState>()(
  subscribeWithSelector((set) => ({
    selectedConnectorId: null,
    isCreateModalOpen: false,
    isEditModalOpen: false,
    isDeleteModalOpen: false,
    isDlqDetailOpen: false,
    selectedDlqEventId: null,
    activeTab: 'overview',

    actions: {
      selectConnector: (id) => set({ selectedConnectorId: id }),
      openCreateModal: () => set({ isCreateModalOpen: true }),
      closeCreateModal: () => set({ isCreateModalOpen: false }),
      openEditModal: (id) => set({ isEditModalOpen: true, selectedConnectorId: id }),
      closeEditModal: () => set({ isEditModalOpen: false }),
      openDeleteModal: (id) => set({ isDeleteModalOpen: true, selectedConnectorId: id }),
      closeDeleteModal: () => set({ isDeleteModalOpen: false }),
      openDlqDetail: (eventId) => set({ isDlqDetailOpen: true, selectedDlqEventId: eventId }),
      closeDlqDetail: () => set({ isDlqDetailOpen: false, selectedDlqEventId: null }),
      setActiveTab: (tab) => set({ activeTab: tab }),
    },
  }))
);

// Atomic selectors
export const useSelectedConnectorId = () => useConnectorStoreInternal((s) => s.selectedConnectorId);
export const useIsCreateModalOpen = () => useConnectorStoreInternal((s) => s.isCreateModalOpen);
export const useIsEditModalOpen = () => useConnectorStoreInternal((s) => s.isEditModalOpen);
export const useIsDeleteModalOpen = () => useConnectorStoreInternal((s) => s.isDeleteModalOpen);
export const useIsDlqDetailOpen = () => useConnectorStoreInternal((s) => s.isDlqDetailOpen);
export const useSelectedDlqEventId = () => useConnectorStoreInternal((s) => s.selectedDlqEventId);
export const useActiveTab = () => useConnectorStoreInternal((s) => s.activeTab);

// Single actions hook
export const useConnectorActions = () => useConnectorStoreInternal((s) => s.actions);
