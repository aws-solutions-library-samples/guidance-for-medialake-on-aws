/**
 * CardOverlay — hover gradient scrim over the media area.
 *
 * Sits under the ActionBar/Badges so overlaid content stays readable on
 * bright thumbnails. Revealed via CardInteractionContext (hover or focus),
 * pure CSS opacity transition.
 */

import type { ReactNode } from 'react';
import { clsx } from 'clsx';
import { useCardInteraction } from './CardInteractionContext';

export interface CardOverlayProps {
  className?: string;
  children?: ReactNode;
}

export function CardOverlay({ className, children }: CardOverlayProps) {
  const { isHovered, isFocused } = useCardInteraction();
  const visible = isHovered || isFocused;

  return (
    <div
      aria-hidden={!children || undefined}
      className={clsx(
        'pointer-events-none absolute inset-0',
        'bg-gradient-to-t from-overlay-heavy via-transparent to-transparent',
        'transition-opacity duration-200',
        visible ? 'opacity-100' : 'opacity-0',
        className
      )}
      data-slot="card-overlay"
    >
      {children}
    </div>
  );
}
