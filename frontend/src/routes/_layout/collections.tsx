import { createFileRoute, Outlet } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';

export const Route = createFileRoute('/_layout/collections')({
  component: CollectionsLayout,
});

/**
 * Collections layout — permission gate and nothing else.
 *
 * The hierarchy tree used to live here so that expansion survived navigation. It now sits
 * inside the page, because a sibling of `<Outlet>` starts at the top of the content area
 * and therefore lined up with the page TITLE rather than with the first collection, and no
 * amount of padding here can know how tall a given page's header is.
 *
 * Nothing was lost by moving it: expansion is held in a module-level store
 * (`tree-store.ts`), so it survives the unmount. Only the tree's scroll offset resets.
 */
function CollectionsLayout() {
  return (
    <RequirePermission action="read" subject="Collection">
      <Outlet />
    </RequirePermission>
  );
}
