/**
 * Shared, standardized toast system — the ONE toast surface for the app.
 *
 * Built on React Aria's ToastQueue/ToastRegion primitives (accessibility, timer
 * semantics, pause-on-hover, SR announcements) with a stable platform API,
 * policy layer, telemetry, severity theming, and lifetime/task progress.
 *
 * Usage:
 *   import { toast } from '@/shared/toast';
 *   toast.success('Saved', { description: 'Your changes were saved.' });
 *   toast.error('Delete failed', { action: { label: 'Retry', onClick: retry } });
 *   toast.promise(upload, { loading: 'Uploading…', success: 'Done', error: 'Failed' });
 *   toast('Uploading…', { id, showLifetimeProgress: true });      // lifetime bar
 *   toast.loading('Importing…', { id, progress: 42 });            // task bar
 *
 * Provider (mount once at the app shell):
 *   import { Toaster } from '@/shared/toast';
 *
 * Do NOT import a toast vendor (react-aria-components toast internals, etc.) or
 * feature-local helpers directly — this module is the stable platform API.
 */

export { toast } from './toast';
export type { ToastOptions, PromiseMessages, SharedToast } from './toast';
export { Toaster } from './Toaster';
export type { ToasterProps } from './Toaster';
export { ToastProgress } from './ToastProgress';
export type { ToastProgressProps } from './ToastProgress';
export type { ToastSeverity } from './policy';
export type { ToastContent, ToastAction } from './types';
