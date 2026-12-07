/**
 * Header — Lightweight styled `<header>` element for section headings.
 *
 * A simple semantic HTML header.
 * Primarily used as a section header inside dropdown menus (Dropdown.Section).
 *
 * Uses RAC's `Header` component internally to maintain accessibility
 * integration with RAC's collection components (Menu, ListBox, etc.).
 */

import { Header as RACHeader } from 'react-aria-components';
import { clsx } from 'clsx';
import type { HTMLAttributes, ReactNode } from 'react';

// Types

export interface HeaderProps extends HTMLAttributes<HTMLElement> {
  children: ReactNode;
}

// Header

export function Header({ children, className, ...props }: HeaderProps) {
  return (
    <RACHeader
      {...props}
      className={clsx(
        'text-xs font-semibold px-2 pb-0.5',
        'text-[var(--color-text-secondary)]',
        className
      )}
    >
      {children}
    </RACHeader>
  );
}
