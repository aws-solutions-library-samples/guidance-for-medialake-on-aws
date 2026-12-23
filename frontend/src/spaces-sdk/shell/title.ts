import { useEffect } from 'react';
import { useSpace } from '@/features/spaces/context';
import { setSpaceTitle } from '@/features/spaces/placeTitle';

/**
 * Name the active Space's session row. While the calling component is mounted, the shell uses
 * `title` for this Space's place instead of the Space name, the page label and the search words
 * it would build. Pass `undefined` (or an empty string) to go back to the shell's own title.
 *
 * The value stays in memory; the shell writes the saved place itself, after a pause or when the
 * user leaves. The title is shown as plain text, on one line, cut at 200 characters.
 */
export function useSpaceTitle(title: string | undefined): void {
  const { id } = useSpace();
  useEffect(() => {
    setSpaceTitle(id, title);
    return () => setSpaceTitle(id, undefined);
  }, [id, title]);
}
