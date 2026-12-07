/**
 * App-wide upload manager.
 *
 * Hosts ONE long-lived Uppy instance (via useAssetUpload) at the layout root so
 * uploads keep running when the user closes the modal and navigates elsewhere
 * in the SPA ("click away"); the UploadTray stays visible as the progress
 * surface and reopens the modal on demand. Also owns the selected destination
 * and the modal's open state so both the modal and the tray share one source
 * of truth.
 */

import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { registerInFlightWork } from '@/shared/utils/inFlightWork';
import type { ReactNode } from 'react';
import { useAssetUpload } from '../hooks/useAssetUpload';
import type { UploadDestination, UploadResult } from '../config/types';

interface UploadManagerValue {
  // Upload engine (single Uppy instance, survives navigation)
  uppy: ReturnType<typeof useAssetUpload>['uppy'];
  files: ReturnType<typeof useAssetUpload>['files'];
  totalProgress: number;
  isUploading: boolean;
  upload: () => Promise<unknown>;
  cancelAll: () => void;
  removeFile: (fileId: string) => void;
  // Destination selection (shared by modal + tray)
  destination: UploadDestination;
  setDestination: (destination: UploadDestination) => void;
  // Modal state
  isModalOpen: boolean;
  openModal: () => void;
  closeModal: () => void;
  // Last completed batch (drives the tray's "done" affordance)
  lastResults: UploadResult[];
  clearLastResults: () => void;
}

const UploadManagerContext = createContext<UploadManagerValue | null>(null);

/**
 * The modal controls on their own, for consumers that only open/close the
 * modal (the app shell). Kept out of the main value on purpose: that value
 * changes on every Uppy progress tick, and the shell re-rendered once per tick
 * while it only needed these three fields (31 shell renders measured in one
 * 60 MB upload on a compiled build).
 */
interface UploadModalControls {
  isModalOpen: boolean;
  openModal: () => void;
  closeModal: () => void;
}

const UploadModalControlsContext = createContext<UploadModalControls | null>(null);

interface UploadManagerProviderProps {
  children: ReactNode;
  onUploadComplete?: (results: UploadResult[]) => void;
  onError?: (error: Error) => void;
}

export function UploadManagerProvider({
  children,
  onUploadComplete,
  onError,
}: UploadManagerProviderProps) {
  const [destination, setDestination] = useState<UploadDestination>({});
  const [isModalOpen, setIsModalOpen] = useState(false);
  const [lastResults, setLastResults] = useState<UploadResult[]>([]);

  const { uppy, files, totalProgress, isUploading, upload, cancelAll, removeFile } = useAssetUpload(
    {
      destination,
      onSuccess: (results) => {
        setLastResults(results);
        onUploadComplete?.(results);
      },
      onError,
    }
  );

  const openModal = useCallback(() => setIsModalOpen(true), []);
  const closeModal = useCallback(() => setIsModalOpen(false), []);
  const clearLastResults = useCallback(() => setLastResults([]), []);

  // Let a tenant switch finish in-flight uploads before the JWT is refreshed.
  // Upload sessions are tenant-partitioned, so a session created under the
  // previous tenant cannot be completed once the token carries a new one --
  // the object would be left in S3 with no asset and no pipeline run. Draining
  // here is the only point where that work can still succeed; completing it
  // across the boundary is not an acceptable alternative.
  useEffect(() => {
    if (!isUploading) return;

    // A drain requested while this upload is active waits here. The effect
    // cleanup runs both when the upload completes and when the app shell
    // unmounts; in either case every caller must be released. The old 250ms
    // polling interval outlived an unmounted provider because its ref remained
    // true forever, leaking the interval and forcing tenant switching to wait
    // for drainInFlightWork's 30-second timeout.
    const waiters = new Set<() => void>();
    const unregister = registerInFlightWork(
      () =>
        new Promise<void>((resolve) => {
          waiters.add(resolve);
        })
    );

    return () => {
      unregister();
      for (const resolve of waiters) resolve();
      waiters.clear();
    };
  }, [isUploading]);

  const controls = useMemo<UploadModalControls>(
    () => ({ isModalOpen, openModal, closeModal }),
    [isModalOpen, openModal, closeModal]
  );

  const value = useMemo<UploadManagerValue>(
    () => ({
      uppy,
      files,
      totalProgress,
      isUploading,
      upload,
      cancelAll,
      removeFile,
      destination,
      setDestination,
      isModalOpen,
      openModal,
      closeModal,
      lastResults,
      clearLastResults,
    }),
    [
      uppy,
      files,
      totalProgress,
      isUploading,
      upload,
      cancelAll,
      removeFile,
      destination,
      isModalOpen,
      openModal,
      closeModal,
      lastResults,
      clearLastResults,
    ]
  );

  return (
    <UploadModalControlsContext.Provider value={controls}>
      <UploadManagerContext.Provider value={value}>{children}</UploadManagerContext.Provider>
    </UploadModalControlsContext.Provider>
  );
}

/**
 * Open/close the upload modal without subscribing to upload progress. Use this
 * anywhere that does not render progress, files or results.
 */
export function useUploadModalControls(): UploadModalControls {
  const value = useContext(UploadModalControlsContext);
  if (!value) {
    throw new Error('useUploadModalControls must be used within an UploadManagerProvider');
  }
  return value;
}

export function useUploadManager(): UploadManagerValue {
  const value = useContext(UploadManagerContext);
  if (!value) {
    throw new Error('useUploadManager must be used within an UploadManagerProvider');
  }
  return value;
}
