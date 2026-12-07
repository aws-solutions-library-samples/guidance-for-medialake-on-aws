/**
 * Validation for a provider "get a key" URL declared by a node manifest.
 *
 * The URL is manifest DATA rendered as a link, so only an absolute `https:` URL
 * is accepted — a `javascript:` scheme, a relative path or unparseable text
 * yields `null` and the caller renders no link.
 */

export function safeHelpUrl(href: string | null | undefined): string | null {
  if (!href) return null;
  try {
    const url = new URL(href);
    return url.protocol === 'https:' ? url.href : null;
  } catch {
    return null;
  }
}
