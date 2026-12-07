/** Formatting for download sizes and restore waits (locale-aware via Intl). */

export function formatBytes(bytes: number | null | undefined, locale?: string): string {
  const value = Math.max(0, Number(bytes) || 0);
  const units = ['byte', 'kilobyte', 'megabyte', 'gigabyte', 'terabyte'] as const;
  let index = 0;
  let scaled = value;
  while (scaled >= 1024 && index < units.length - 1) {
    scaled /= 1024;
    index += 1;
  }
  return new Intl.NumberFormat(locale, {
    style: 'unit',
    unit: units[index],
    unitDisplay: 'short',
    maximumFractionDigits: index === 0 ? 0 : 1,
  }).format(scaled);
}

/** `minutes` as the largest sensible unit: "5 min", "3 hr", "2 days". */
export function formatWait(minutes: number, locale?: string): string {
  const fmt = (value: number, unit: 'minute' | 'hour' | 'day') =>
    new Intl.NumberFormat(locale, {
      style: 'unit',
      unit,
      unitDisplay: 'short',
      maximumFractionDigits: 0,
    }).format(value);
  if (minutes < 60) return fmt(minutes, 'minute');
  if (minutes < 48 * 60) return fmt(Math.round(minutes / 60), 'hour');
  return fmt(Math.round(minutes / (24 * 60)), 'day');
}

export function formatWaitRange(min: number, max: number, locale?: string): string {
  return `${formatWait(min, locale)} – ${formatWait(max, locale)}`;
}
