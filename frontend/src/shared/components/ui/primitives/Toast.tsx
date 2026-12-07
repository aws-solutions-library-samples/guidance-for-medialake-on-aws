/**
 * Toast — re-export of the consolidated shared toast system.
 *
 * The implementation now lives in `@/shared/toast` (policy + telemetry +
 * theming + the stable API). This module remains only as the design-system
 * primitive entry point; it adds no behavior of its own. Prefer importing from
 * `@/shared/toast` in new code.
 */

export { Toaster, toast } from '@/shared/toast';
export type { ToasterProps } from '@/shared/toast';
