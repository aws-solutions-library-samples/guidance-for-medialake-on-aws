import { describe, expect, it } from 'vitest';
import { usePerformanceMonitor } from './performanceMonitor';

describe('usePerformanceMonitor', () => {
  it('returns stable module-level action identities', () => {
    const first = usePerformanceMonitor();
    const second = usePerformanceMonitor();

    expect(second).toBe(first);
    expect(second.startMonitoring).toBe(first.startMonitoring);
    expect(second.stopMonitoring).toBe(first.stopMonitoring);
    expect(second.forceGC).toBe(first.forceGC);
    expect(second.getMemoryUsage).toBe(first.getMemoryUsage);
  });
});
