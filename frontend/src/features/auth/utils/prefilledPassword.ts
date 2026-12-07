/**
 * Prefilled-password links: `/login?email=…#password=…`.
 *
 * The ops console's one-click "Log me in" provisions a login and opens the sign-in
 * page with the credentials filled in. The password rides in the URL FRAGMENT, not
 * the query string: a fragment is never sent to the server, so it stays out of
 * CloudFront access logs and Referer headers.
 */

/**
 * Take a prefilled password from the URL fragment and remove it from the URL.
 *
 * Returns the password, or '' when there is none. The fragment is stripped with
 * `history.replaceState` so the password does not linger in the address bar or the
 * history entry; any other fragment parameters, the path and the query are kept.
 */
export function takePasswordFromFragment(): string {
  const raw = window.location.hash.replace(/^#/, '');
  if (!raw) return '';
  const params = new URLSearchParams(raw);
  const password = params.get('password');
  if (!password) return '';
  params.delete('password');
  const rest = params.toString();
  const url = `${window.location.pathname}${window.location.search}${rest ? `#${rest}` : ''}`;
  // Keep the router's history state; only the URL changes.
  window.history.replaceState(window.history.state, '', url);
  return password;
}
