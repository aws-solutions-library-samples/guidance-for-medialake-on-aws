/**
 * A Space's icon, by the lucide name its manifest gives (`"MessagesSquare"`).
 *
 * shortcut: a curated list, so the launcher does not bundle every icon of the library. A name
 * not in the list draws the generic grid icon. Widen the list when a Space needs another icon.
 */
import {
  Bot,
  Boxes,
  Film,
  FolderOpen,
  Image,
  Inbox,
  LayoutDashboard,
  LayoutGrid,
  Library,
  ListChecks,
  MessagesSquare,
  Newspaper,
  Rss,
  Search,
  Settings,
  Sparkles,
  Terminal,
  Users,
  type LucideIcon,
} from 'lucide-react';

const ICONS: Record<string, LucideIcon> = {
  Bot,
  Boxes,
  Film,
  FolderOpen,
  Image,
  Inbox,
  LayoutDashboard,
  LayoutGrid,
  Library,
  ListChecks,
  MessagesSquare,
  Newspaper,
  Rss,
  Search,
  Settings,
  Sparkles,
  Terminal,
  Users,
};

export function SpaceIcon({ name, className }: { name: string; className?: string }) {
  const Icon = Object.prototype.hasOwnProperty.call(ICONS, name) ? ICONS[name] : LayoutGrid;
  return <Icon className={className} aria-hidden="true" />;
}
