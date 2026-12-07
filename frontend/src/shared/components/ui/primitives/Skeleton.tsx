/**
 * Skeleton — pulsing placeholder animation for loading states.
 *
 * Uses surface background color from CSS variables. CSS-only animation.
 */

import { type HTMLAttributes } from 'react';
import { clsx } from 'clsx';

// Types

export type SkeletonVariant = 'text' | 'circular' | 'rectangular';

export interface SkeletonProps extends HTMLAttributes<HTMLDivElement> {
  /** Shape variant */
  variant?: SkeletonVariant;
  /** Width (CSS value, e.g. '100%', '200px') */
  width?: string;
  /** Height (CSS value, e.g. '1rem', '40px') */
  height?: string;
}

// Variant classes

const variantClasses: Record<SkeletonVariant, string> = {
  text: 'rounded-md h-4 w-full',
  circular: 'rounded-full',
  rectangular: 'rounded-xl',
};

// Skeleton

export function Skeleton({
  variant = 'text',
  width,
  height,
  className,
  style,
  ...props
}: SkeletonProps) {
  return (
    <div
      aria-hidden="true"
      className={clsx('animate-pulse bg-[var(--surface-bg)]', variantClasses[variant], className)}
      style={{ width, height, ...style }}
      {...props}
    />
  );
}
