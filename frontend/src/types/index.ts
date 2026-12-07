import type { ComponentType, ReactNode } from 'react';

export type Theme = 'light' | 'dark';

export interface SidebarState {
  left: boolean;
}

export interface NavItem {
  id: string;
  label: string;
  icon: ComponentType<{ className?: string }>;
  isActive?: boolean;
}

export interface NotificationItem {
  id: string;
  title: string;
  description: string;
  time: string;
}

export interface MenuSection {
  id: string;
  title: string;
  items: MenuItem[];
}

export interface MenuItem {
  id: string;
  label: string;
  icon: ComponentType<{ className?: string }>;
  onClick?: () => void;
}

export interface Orb {
  id: number;
  size: number;
  color: string;
  left: string;
  top: string;
  duration: string;
  delay: string;
  opacity?: number;
}

export interface SearchParams {
  query: string;
  semantic: boolean;
  /**
   * Facet values compiled from inline `@` tokens in the query text.
   *
   * Keyed by logical field id, same shape as the URL's `f` param and the request body's
   * `filters.values`. Absent when the query contained no resolvable token, so a caller that
   * predates this feature is unaffected.
   */
  facetValues?: Record<string, string[]>;
  /**
   * Whether this submission edits the query currently on screen (`edit`) or starts a fresh
   * search (`new`). Decided by the input, which is the only thing that knows whether the text
   * it holds began as the committed query — see `nextSearchAddress`.
   */
  origin: 'new' | 'edit';
}

export interface SearchInputProps {
  placeholder?: string;
  onSearch?: (params: SearchParams) => void;
  className?: string;
  /**
   * A control rendered inside the pill at its LEFT edge, before the text — the search
   * scope. A render function rather than a node because the control previews what the
   * text being typed will do, so it needs the live, uncommitted value.
   */
  leading?: (state: { query: string }) => ReactNode;
  /**
   * The query the results on screen were produced by — the address's `q` on the search route,
   * `undefined` everywhere else. The box hydrates from it so a reloaded, shared or replayed
   * search shows its own text and can be edited in place.
   */
  committedQuery?: string;
  /**
   * Changes whenever the committed query should REPLACE the box even if the reader has typed:
   * browser back/forward, a history or saved-search replay. Ordinary refinements (a facet, the
   * sort, the scope) do not change it, so a draft being typed is never overwritten by them.
   */
  committedKey?: string;
}

export interface SidebarMenuItem {
  id: string;
  label: string;
  icon: ComponentType<{ className?: string }>;
  path: string;
  description?: string;
}

export interface TopBarProps {
  onUploadClick: () => void;
  onChatClick: () => void;
  onBinClick: () => void;
  binCount?: number;
  /** Jobs the user started that are still running (shown as a dot on the Bin button). */
  activeJobCount?: number;
}

// Media Types
export type MediaType = 'audio' | 'image' | 'video';

export interface MediaItem {
  id: string;
  type: MediaType;
  title: string;
  artist?: string;
  duration?: string;
  size?: string;
  url: string;
  thumbnail?: string;
  metadata: {
    filename?: string;
    fileType?: string;
    fileSize?: string;
    dimensions?: string;
    duration?: string;
    dateCreated?: string;
    dateModified?: string;
    description?: string;
    tags?: string[];
    uploadDate?: string;
    views?: number;
    likes?: number;
  };
}
