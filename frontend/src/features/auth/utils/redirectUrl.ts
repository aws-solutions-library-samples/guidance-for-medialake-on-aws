/**
 * Redirect URL Utilities
 *
 * Provides validation and sanitization for redirect URLs to prevent
 * open redirect vulnerabilities and ensure secure post-login navigation.
 */

/** Default route to redirect to when no valid redirect URL is provided */
const DEFAULT_REDIRECT = '/';

/** Login route path */
const LOGIN_PATH = '/login';

const VALIDATION_ORIGIN = 'https://medialake.invalid';

function decodePathForValidation(value: string): string | null {
  let decoded = value;
  for (let attempt = 0; attempt < 8; attempt += 1) {
    try {
      const next = decodeURIComponent(decoded);
      if (next === decoded) return decoded;
      decoded = next;
    } catch {
      // A later failure can be a valid encoded literal percent (`%25`). The raw
      // path must still decode successfully once so malformed input fails closed.
      return attempt === 0 ? null : decoded;
    }
  }
  return null;
}

/**
 * Validates that a URL is safe for redirection.
 * Only allows same-origin relative paths to prevent open redirect attacks.
 *
 * @param url - The URL to validate
 * @returns true if the URL is a valid internal redirect target
 *
 * @example
 * isValidRedirectUrl('/dashboard') // true
 * isValidRedirectUrl('/assets/123') // true
 * isValidRedirectUrl('https://evil.com') // false
 * isValidRedirectUrl('//evil.com') // false
 * isValidRedirectUrl('javascript:alert(1)') // false
 */
export function isValidRedirectUrl(url: string): boolean {
  // Empty or whitespace-only URLs are invalid
  if (!url || !url.trim()) {
    return false;
  }

  const trimmedUrl = url.trim();

  // Must start with a single forward slash (relative path)
  // Reject protocol-relative URLs (//), absolute URLs, and other schemes
  if (!trimmedUrl.startsWith('/') || trimmedUrl.startsWith('//')) {
    return false;
  }

  // Reject backslash-based attacks (browsers may interpret /\ as //)
  if (trimmedUrl.includes('\\')) {
    return false;
  }

  // Decode once across the whole destination to retain the existing defenses
  // against malformed encodings, encoded slashes, schemes, and backslashes.
  let decodedUrl: string;
  try {
    decodedUrl = decodeURIComponent(trimmedUrl);
  } catch {
    return false;
  }
  if (!decodedUrl.startsWith('/') || decodedUrl.startsWith('//') || decodedUrl.includes('\\')) {
    return false;
  }

  const lowerUrl = decodedUrl.toLowerCase();
  if (
    lowerUrl.includes('javascript:') ||
    lowerUrl.includes('data:') ||
    lowerUrl.includes('vbscript:') ||
    lowerUrl.includes('://')
  ) {
    return false;
  }

  let parsed: URL;
  try {
    parsed = new URL(trimmedUrl, VALIDATION_ORIGIN);
  } catch {
    return false;
  }
  if (parsed.origin !== VALIDATION_ORIGIN) {
    return false;
  }

  // Decode only the pathname repeatedly. Decoding the query/hash repeatedly
  // would reject valid values containing an encoded literal percent (`%25`).
  const decodedPath = decodePathForValidation(parsed.pathname);
  if (
    !decodedPath ||
    !decodedPath.startsWith('/') ||
    decodedPath.startsWith('//') ||
    decodedPath.includes('\\') ||
    decodedPath.includes('://')
  ) {
    return false;
  }

  let normalizedPath: string;
  try {
    normalizedPath = new URL(decodedPath, VALIDATION_ORIGIN).pathname;
  } catch {
    return false;
  }

  // Route matching is case-insensitive, so canonical login self-targets must be too.
  normalizedPath = normalizedPath.replace(/\/+$/, '').toLowerCase() || '/';
  return normalizedPath !== LOGIN_PATH;
}

/**
 * Extracts and validates the redirect URL from search params.
 * Returns the default redirect if the URL is missing or invalid.
 *
 * @param searchParams - URLSearchParams or plain object with redirect param
 * @param fallback - Optional fallback URL (defaults to '/')
 * @returns A validated redirect URL
 *
 * @example
 * getRedirectUrl(new URLSearchParams('redirect=/dashboard')) // '/dashboard'
 * getRedirectUrl(new URLSearchParams('redirect=https://evil.com')) // '/'
 * getRedirectUrl(new URLSearchParams('')) // '/'
 */
export function getRedirectUrl(
  searchParams: URLSearchParams | Record<string, string | undefined>,
  fallback: string = DEFAULT_REDIRECT
): string {
  let redirectParam: string | null | undefined;

  if (searchParams instanceof URLSearchParams) {
    redirectParam = searchParams.get('redirect');
  } else {
    redirectParam = searchParams.redirect;
  }

  if (!redirectParam) {
    return fallback;
  }

  // Validate the redirect URL
  if (isValidRedirectUrl(redirectParam)) {
    return redirectParam;
  }

  return fallback;
}

/**
 * Creates a login URL with an optional redirect parameter.
 * The redirect URL is validated before being included.
 *
 * @param redirectTo - The URL to redirect to after login
 * @returns The login URL with encoded redirect parameter
 *
 * @example
 * createLoginUrl('/dashboard') // '/login?redirect=%2Fdashboard'
 * createLoginUrl('https://evil.com') // '/login' (invalid URL ignored)
 */
export function createLoginUrl(redirectTo?: string): string {
  if (!redirectTo || !isValidRedirectUrl(redirectTo)) {
    return LOGIN_PATH;
  }

  const params = new URLSearchParams();
  params.set('redirect', redirectTo);

  return `${LOGIN_PATH}?${params.toString()}`;
}

/**
 * Gets the current path for use as a redirect target.
 * Combines pathname, search params, and hash.
 *
 * @returns The current URL path suitable for redirect parameter
 */
export function getCurrentPath(): string {
  if (typeof window === 'undefined') {
    return DEFAULT_REDIRECT;
  }

  const { pathname, search, hash } = window.location;
  return `${pathname}${search}${hash}`;
}

/** Storage key that carries the deep link across the Hosted UI round trip. */
const OAUTH_REDIRECT_KEY = 'ml.postLoginRedirect';

/**
 * Remembers where to go after an OAuth (SSO) sign-in. The Hosted UI returns to one
 * fixed callback URL and drops any `redirect` param, so the target is kept here.
 * Only a valid redirect is stored; anything else clears a stale value.
 */
export function saveOAuthRedirect(redirect: string | undefined): void {
  try {
    if (redirect && isValidRedirectUrl(redirect)) {
      window.sessionStorage.setItem(OAUTH_REDIRECT_KEY, redirect);
    } else {
      window.sessionStorage.removeItem(OAUTH_REDIRECT_KEY);
    }
  } catch {
    // Storage can be unavailable (private mode); the user lands on the default route.
  }
}

/** Returns the saved OAuth redirect once and removes it. Undefined when none or invalid. */
export function takeOAuthRedirect(): string | undefined {
  try {
    const value = window.sessionStorage.getItem(OAUTH_REDIRECT_KEY);
    window.sessionStorage.removeItem(OAUTH_REDIRECT_KEY);
    return value && isValidRedirectUrl(value) ? value : undefined;
  } catch {
    return undefined;
  }
}
