/** The launcher's greeting: the time-of-day phrase and the user's first name. */

export function greetingKey(
  hour: number
): 'GREETING_MORNING' | 'GREETING_AFTERNOON' | 'GREETING_EVENING' {
  if (hour < 12) return 'GREETING_MORNING';
  if (hour < 18) return 'GREETING_AFTERNOON';
  return 'GREETING_EVENING';
}

export function firstName(displayName: string | undefined): string {
  return displayName?.trim().split(/\s+/)[0] ?? '';
}
