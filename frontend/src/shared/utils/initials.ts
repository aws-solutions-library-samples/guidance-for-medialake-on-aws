/**
 * User initials derivation.
 *
 * Single source of truth for turning a user's display name / email into
 * avatar initials, shared by the profile header and the sidebar user menu.
 */

/**
 * Derive up-to-two-character initials for an avatar.
 *
 * Prefers the display name ("Jane Doe" → "JD", "Jane" → "JA"),
 * falls back to the first letter of the email, then "?".
 */
export function getInitials(displayName: string, email: string): string {
  // Try display name first
  if (displayName && displayName.trim()) {
    const parts = displayName.trim().split(/\s+/);
    if (parts.length >= 2) {
      return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
    }
    if (parts.length === 1) {
      return parts[0].slice(0, 2).toUpperCase();
    }
  }
  // Fall back to email initial
  if (email) {
    return email[0].toUpperCase();
  }
  return '?';
}
