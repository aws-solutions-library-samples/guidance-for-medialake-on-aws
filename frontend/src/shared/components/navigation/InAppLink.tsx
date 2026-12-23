/**
 * An anchor to an in-app address that navigates without reloading the app.
 *
 * A bare `<a href="/assets/…">` is a full page load: the bundle, the session restore and
 * every cached query start over, and the page being left loses its in-memory state. This
 * keeps the anchor (so new-tab, copy-link and middle-click behave as the browser intends)
 * and routes a plain left click through the router instead.
 *
 * Outside a router (an isolated component test) it is just the anchor.
 */
import type { AnchorHTMLAttributes, MouseEvent } from 'react';
import { useRouter } from '@tanstack/react-router';
import { mapHref, usePathMap } from './spaceLinks';

export type InAppLinkProps = AnchorHTMLAttributes<HTMLAnchorElement> & { href: string };

export function InAppLink({ href: given, onClick, target, ...rest }: InAppLinkProps) {
  const map = usePathMap();
  const href = (map && mapHref(map, given)) ?? given;
  const router = useRouter({ warn: false });
  const handleClick = (event: MouseEvent<HTMLAnchorElement>) => {
    onClick?.(event);
    if (event.defaultPrevented || !router) return;
    const plainClick =
      event.button === 0 &&
      !event.metaKey &&
      !event.ctrlKey &&
      !event.shiftKey &&
      !event.altKey &&
      (!target || target === '_self');
    if (!plainClick) return;
    event.preventDefault();
    void router.navigate({ href });
  };
  return <a href={href} target={target} onClick={handleClick} {...rest} />;
}
