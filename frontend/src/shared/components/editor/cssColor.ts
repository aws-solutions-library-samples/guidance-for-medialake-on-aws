/**
 * CSS token → Monaco color resolution.
 *
 * Monaco cannot consume `var()` / `color-mix()` — `defineTheme` needs concrete
 * `#rrggbbaa` values — so the bridge from the central design tokens to a Monaco
 * theme is: read the token off `:root`, let the browser evaluate it to `rgb()`,
 * convert to hex. One implementation, shared by the editor theme and the diff
 * theme, so the two Monaco surfaces cannot drift in how they read the same
 * token system.
 */

export const TRANSPARENT = '#00000000';

/** Resolve any CSS color expression (var/color-mix/named) to `rgb()/rgba()`. */
export function resolveToRgb(value: string): string {
  if (!value) return 'rgba(0, 0, 0, 0)';
  const probe = document.createElement('span');
  probe.style.color = value;
  probe.style.display = 'none';
  document.body.appendChild(probe);
  const resolved = getComputedStyle(probe).color;
  probe.remove();
  return resolved || 'rgba(0, 0, 0, 0)';
}

/** Convert an `rgb()/rgba()` string to Monaco's `#rrggbbaa`. */
export function rgbToHex8(rgb: string): string {
  const match = /rgba?\(([^)]+)\)/.exec(rgb);
  if (!match) return TRANSPARENT;
  const parts = match[1].split(',').map((p) => p.trim());
  const channel = (value: string) => {
    const n = Math.round(Number.parseFloat(value));
    return Number.isFinite(n) ? Math.min(255, Math.max(0, n)).toString(16).padStart(2, '0') : '00';
  };
  const alpha =
    parts[3] !== undefined
      ? Math.round(Math.min(1, Math.max(0, Number.parseFloat(parts[3]))) * 255)
          .toString(16)
          .padStart(2, '0')
      : 'ff';
  return `#${channel(parts[0])}${channel(parts[1])}${channel(parts[2])}${alpha}`;
}

/** Read one CSS custom property off `:root` and convert it to Monaco hex8. */
export function resolveTokenToHex8(token: string): string {
  const raw = getComputedStyle(document.documentElement).getPropertyValue(token).trim();
  return rgbToHex8(resolveToRgb(raw));
}

/** True when the app is in dark color mode (drives the Monaco base theme). */
export function isDarkMode(): boolean {
  return document.documentElement.classList.contains('dark');
}
