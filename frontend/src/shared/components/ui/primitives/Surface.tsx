/**
 * Surface — themed non-interactive container with Header, Body, Footer sub-components.
 *
 * Uses `surfaceClasses()` from `@/config/surface` for base styling.
 * No conditional glass/solid logic — CSS variables handle visual mode.
 */

import { forwardRef, type HTMLAttributes, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { surfaceClasses, type SurfaceVariant } from '@/config/surface';

// Types

export interface SurfaceProps extends HTMLAttributes<HTMLDivElement> {
  /** Surface variant controlling visual style */
  variant?: SurfaceVariant;
  /** Enable hover lift effect */
  hover?: boolean;
  children?: ReactNode;
}

// Sub-components

function SurfaceHeader({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      className={clsx('px-4 py-3 border-b border-[var(--surface-border)]', className)}
      {...props}
    />
  );
}
SurfaceHeader.displayName = 'Surface.Header';

function SurfaceBody({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return <div className={clsx('px-4 py-3', className)} {...props} />;
}
SurfaceBody.displayName = 'Surface.Body';

function SurfaceFooter({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      className={clsx('px-4 py-3 border-t border-[var(--surface-border)]', className)}
      {...props}
    />
  );
}
SurfaceFooter.displayName = 'Surface.Footer';

// Surface

const SurfaceRoot = forwardRef<HTMLDivElement, SurfaceProps>(
  ({ variant = 'card', hover = false, className, ...props }, ref) => {
    return (
      <div
        ref={ref}
        className={clsx(surfaceClasses(variant, { hover }), 'text-[var(--color-text)]', className)}
        {...props}
      />
    );
  }
);
SurfaceRoot.displayName = 'Surface';

// Compound export

export const Surface = Object.assign(SurfaceRoot, {
  Header: SurfaceHeader,
  Body: SurfaceBody,
  Footer: SurfaceFooter,
});
