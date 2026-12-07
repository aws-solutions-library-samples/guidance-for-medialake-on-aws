// Performance monitoring utilities for detecting memory leaks
import { logger } from './logger';

// Type for Chrome's non-standard performance.memory API
interface PerformanceMemory {
  usedJSHeapSize: number;
  totalJSHeapSize: number;
  jsHeapSizeLimit: number;
}

interface PerformanceWithMemory extends Performance {
  memory?: PerformanceMemory;
}

// Type for Chrome's gc function
interface WindowWithGC extends Window {
  gc?: () => void;
}

export class PerformanceMonitor {
  private static instance: PerformanceMonitor;
  private memoryCheckInterval: ReturnType<typeof setInterval> | null = null;
  private initialMemory: number = 0;
  private isMonitoring: boolean = false;

  static getInstance(): PerformanceMonitor {
    if (!PerformanceMonitor.instance) {
      PerformanceMonitor.instance = new PerformanceMonitor();
    }
    return PerformanceMonitor.instance;
  }

  startMonitoring(): void {
    if (this.isMonitoring || typeof window === 'undefined') return;

    this.isMonitoring = true;

    // Record initial memory if available
    const perf = performance as PerformanceWithMemory;
    if (perf.memory) {
      this.initialMemory = perf.memory.usedJSHeapSize;
    }

    // Check memory usage every 30 seconds
    this.memoryCheckInterval = setInterval(() => {
      this.checkMemoryUsage();
    }, 30000);
  }

  stopMonitoring(): void {
    if (!this.isMonitoring) return;

    this.isMonitoring = false;

    if (this.memoryCheckInterval) {
      clearInterval(this.memoryCheckInterval);
      this.memoryCheckInterval = null;
    }
  }

  private checkMemoryUsage(): void {
    if (typeof window === 'undefined') return;

    const perf = performance as PerformanceWithMemory;
    if (!perf.memory) return;

    const memory = perf.memory;
    const currentMemory = memory.usedJSHeapSize;
    const memoryIncrease = currentMemory - this.initialMemory;
    const memoryIncreaseMB = memoryIncrease / (1024 * 1024);

    // Log warning if memory has increased significantly (more than 50MB)
    if (memoryIncreaseMB > 50) {
      logger.warn('Potential memory leak detected', {
        memoryIncreaseMB: memoryIncreaseMB.toFixed(2),
        usedMB: (currentMemory / (1024 * 1024)).toFixed(2),
        totalMB: (memory.totalJSHeapSize / (1024 * 1024)).toFixed(2),
        limitMB: (memory.jsHeapSizeLimit / (1024 * 1024)).toFixed(2),
      });
    }
  }

  // Force garbage collection if available (Chrome DevTools)
  forceGarbageCollection(): void {
    if (typeof window !== 'undefined') {
      const win = window as WindowWithGC;
      if (win.gc) {
        win.gc();
        logger.debug('Forced garbage collection');
      }
    }
  }

  // Get current memory usage
  getCurrentMemoryUsage(): { used: number; total: number; limit: number } | null {
    if (typeof window === 'undefined') {
      return null;
    }

    const perf = performance as PerformanceWithMemory;
    if (!perf.memory) {
      return null;
    }

    const memory = perf.memory;
    return {
      used: memory.usedJSHeapSize,
      total: memory.totalJSHeapSize,
      limit: memory.jsHeapSizeLimit,
    };
  }
}

const monitor = PerformanceMonitor.getInstance();

const performanceMonitorActions = Object.freeze({
  startMonitoring: () => monitor.startMonitoring(),
  stopMonitoring: () => monitor.stopMonitoring(),
  forceGC: () => monitor.forceGarbageCollection(),
  getMemoryUsage: () => monitor.getCurrentMemoryUsage(),
});

// Hook for React components to use stable performance-monitor actions.
export const usePerformanceMonitor = () => performanceMonitorActions;
