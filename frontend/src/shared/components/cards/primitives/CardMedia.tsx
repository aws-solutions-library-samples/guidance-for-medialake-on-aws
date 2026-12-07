/**
 * CardMedia — aspect-ratio-locked media box with letterbox backdrop.
 *
 * The CSS aspect-ratio lock is what keeps virtualized rows at deterministic
 * heights: image loads can never change the box size, so the grid never
 * re-measures on media load (kills measurement loops).
 *
 * Letterbox: when the renderer object-contains its content (thumbnailScale
 * 'fit'), a blurred copy of the thumbnail fills the empty bands.
 */

import type { ReactNode } from 'react';
import { clsx } from 'clsx';
import { ASPECT_RATIO_CSS, CARD_TOKENS, tokenVar } from '../tokens';
import type { AspectRatio } from '../types';

export interface CardMediaProps {
  /**
   * Locks the box to a CSS aspect-ratio (vertical cards). Omit for
   * horizontal cards, where the composer sizes the media box explicitly.
   */
  aspectRatio?: AspectRatio;
  /** Blurred backdrop image behind object-contain content (letterbox). */
  letterboxSrc?: string;
  className?: string;
  children: ReactNode;
}

export function CardMedia({ aspectRatio, letterboxSrc, className, children }: CardMediaProps) {
  return (
    <div
      className={clsx('relative w-full select-none overflow-hidden', className)}
      style={{
        aspectRatio: aspectRatio ? ASPECT_RATIO_CSS[aspectRatio] : undefined,
        background: tokenVar(CARD_TOKENS.mediaBackground),
      }}
      data-slot="card-media"
    >
      {letterboxSrc && (
        <img
          src={letterboxSrc}
          alt=""
          aria-hidden="true"
          draggable={false}
          // Purely decorative (a blurred copy behind the letterbox bands) and always the
          // same URL as the foreground image, so it is a cache hit — but it is still a
          // second decode per card, which is worth deferring off-screen.
          loading="lazy"
          decoding="async"
          className="absolute inset-0 h-full w-full scale-110 object-cover opacity-50 blur-lg"
        />
      )}
      <div className="absolute inset-0">{children}</div>
    </div>
  );
}
