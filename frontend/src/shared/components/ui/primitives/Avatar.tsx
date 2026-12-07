/**
 * Avatar — circular image or initials display with size variants.
 *
 * Uses CSS variables for theme-aware fallback colors.
 */

import React, { type ImgHTMLAttributes, useState } from 'react';
import { clsx } from 'clsx';

// Types

export type AvatarSize = 'sm' | 'md' | 'lg';

export interface AvatarProps extends Omit<ImgHTMLAttributes<HTMLImageElement>, 'size'> {
  /** Display size */
  size?: AvatarSize;
  /** Image source URL */
  src?: string;
  /** Alt text for the image */
  alt?: string;
  /** Initials to show when no image is available */
  initials?: string;
  /** Additional class names for the container */
  className?: string;
  /** Compound children (Avatar.Image, Avatar.Fallback) */
  children?: React.ReactNode;
}

// Size classes

const sizeClasses: Record<AvatarSize, string> = {
  sm: 'w-8 h-8 text-xs',
  md: 'w-10 h-10 text-sm',
  lg: 'w-14 h-14 text-base',
};

// Avatar

export function Avatar({
  size = 'md',
  src,
  alt = '',
  initials,
  className,
  children,
  ...props
}: AvatarProps) {
  const [imgError, setImgError] = useState(false);

  // Check for compound children (Avatar.Image / Avatar.Fallback)
  let compoundSrc: string | undefined = src;
  let compoundAlt: string = alt;
  let fallbackContent: React.ReactNode = initials ?? '?';
  let hasCompoundChildren = false;

  if (children) {
    const childArray = Array.isArray(children) ? children : [children];
    for (const child of childArray) {
      if (child && typeof child === 'object' && 'type' in child) {
        if ((child.type as { displayName?: string })?.displayName === 'Avatar.Image') {
          hasCompoundChildren = true;
          compoundSrc = (child.props as { src?: string }).src;
          compoundAlt = (child.props as { alt?: string }).alt ?? alt;
        } else if ((child.type as { displayName?: string })?.displayName === 'Avatar.Fallback') {
          hasCompoundChildren = true;
          fallbackContent =
            (child.props as { children?: React.ReactNode }).children ?? fallbackContent;
        }
      }
    }
  }

  const showImage = compoundSrc && !imgError;

  return (
    <span
      className={clsx(
        'inline-flex items-center justify-center rounded-full overflow-hidden',
        'bg-[var(--surface-bg)] border border-[var(--surface-border)]',
        'text-[var(--color-text)] font-medium select-none shrink-0',
        sizeClasses[size],
        className
      )}
    >
      {showImage ? (
        <img
          src={compoundSrc}
          alt={compoundAlt}
          onError={() => setImgError(true)}
          className="w-full h-full object-cover"
          {...(hasCompoundChildren ? {} : props)}
        />
      ) : (
        <span
          aria-label={
            compoundAlt || (typeof fallbackContent === 'string' ? fallbackContent : undefined)
          }
        >
          {fallbackContent}
        </span>
      )}
    </span>
  );
}

// Compound sub-components

// eslint-disable-next-line @typescript-eslint/no-unused-vars
function AvatarImage(_: { src: string; alt?: string }) {
  return null; // Rendered by parent Avatar
}
AvatarImage.displayName = 'Avatar.Image';

// eslint-disable-next-line @typescript-eslint/no-unused-vars
function AvatarFallback(_: { children?: React.ReactNode }) {
  return null; // Rendered by parent Avatar
}
AvatarFallback.displayName = 'Avatar.Fallback';

Avatar.Image = AvatarImage;
Avatar.Fallback = AvatarFallback;
