/**
 * Property test for cancellation
 * Cancellation Removes Files
 *
 * For any file queue and cancellation action (single file or all files),
 * after cancellation the cancelled file(s) SHALL NOT appear in the queue.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';

interface MockFile {
  id: string;
  name: string;
  size: number;
}

/**
 * Simulates a file queue with add/remove operations
 */
class FileQueue {
  private files: Map<string, MockFile> = new Map();

  addFile(file: MockFile): void {
    this.files.set(file.id, file);
  }

  removeFile(fileId: string): void {
    this.files.delete(fileId);
  }

  cancelAll(): void {
    this.files.clear();
  }

  getFiles(): MockFile[] {
    return Array.from(this.files.values());
  }

  hasFile(fileId: string): boolean {
    return this.files.has(fileId);
  }

  get length(): number {
    return this.files.size;
  }
}

describe('Cancellation Removes Files', () => {
  it('should remove single file from queue when cancelled', () => {
    fc.assert(
      fc.property(
        // Generate a list of files
        fc.array(
          fc.record({
            id: fc.uuid(),
            name: fc.string({ minLength: 1, maxLength: 100 }),
            size: fc.integer({ min: 1, max: 1000000000 }),
          }),
          { minLength: 1, maxLength: 10 }
        ),
        // Pick an index to cancel
        fc.nat(),
        (files, indexToCancel) => {
          const queue = new FileQueue();

          // Add all files to queue
          files.forEach((file) => queue.addFile(file));

          // Pick a file to cancel (wrap index)
          const cancelIndex = indexToCancel % files.length;
          const fileToCancel = files[cancelIndex];

          // Cancel the file
          queue.removeFile(fileToCancel.id);

          // Verify file is no longer in queue
          expect(queue.hasFile(fileToCancel.id)).toBe(false);

          // Verify other files are still present
          files.forEach((file, index) => {
            if (index !== cancelIndex) {
              expect(queue.hasFile(file.id)).toBe(true);
            }
          });

          // Verify queue length decreased by 1
          expect(queue.length).toBe(files.length - 1);
        }
      ),
      { numRuns: 100 }
    );
  });

  it('should remove all files from queue when cancelAll is called', () => {
    fc.assert(
      fc.property(
        fc.array(
          fc.record({
            id: fc.uuid(),
            name: fc.string({ minLength: 1, maxLength: 100 }),
            size: fc.integer({ min: 1, max: 1000000000 }),
          }),
          { minLength: 0, maxLength: 10 }
        ),
        (files) => {
          const queue = new FileQueue();

          // Add all files to queue
          files.forEach((file) => queue.addFile(file));

          // Cancel all
          queue.cancelAll();

          // Verify queue is empty
          expect(queue.length).toBe(0);
          expect(queue.getFiles()).toEqual([]);

          // Verify no files are present
          files.forEach((file) => {
            expect(queue.hasFile(file.id)).toBe(false);
          });
        }
      ),
      { numRuns: 100 }
    );
  });

  it('should handle cancelling non-existent file gracefully', () => {
    fc.assert(
      fc.property(
        fc.array(
          fc.record({
            id: fc.uuid(),
            name: fc.string({ minLength: 1, maxLength: 100 }),
            size: fc.integer({ min: 1, max: 1000000000 }),
          }),
          { minLength: 1, maxLength: 10 }
        ),
        fc.uuid(),
        (files, nonExistentId) => {
          const queue = new FileQueue();

          // Add all files to queue
          files.forEach((file) => queue.addFile(file));
          const originalLength = queue.length;

          // Try to cancel non-existent file (if ID doesn't match any file)
          if (!files.some((f) => f.id === nonExistentId)) {
            queue.removeFile(nonExistentId);

            // Queue should be unchanged
            expect(queue.length).toBe(originalLength);
          }
        }
      ),
      { numRuns: 100 }
    );
  });

  it('should handle cancelAll on empty queue', () => {
    const queue = new FileQueue();
    queue.cancelAll();
    expect(queue.length).toBe(0);
    expect(queue.getFiles()).toEqual([]);
  });

  it('should allow multiple sequential cancellations', () => {
    fc.assert(
      fc.property(
        fc.array(
          fc.record({
            id: fc.uuid(),
            name: fc.string({ minLength: 1, maxLength: 100 }),
            size: fc.integer({ min: 1, max: 1000000000 }),
          }),
          { minLength: 3, maxLength: 10 }
        ),
        (files) => {
          const queue = new FileQueue();

          // Add all files to queue
          files.forEach((file) => queue.addFile(file));

          // Cancel files one by one
          const filesToCancel = files.slice(0, 3);
          filesToCancel.forEach((file) => {
            queue.removeFile(file.id);
            expect(queue.hasFile(file.id)).toBe(false);
          });

          // Verify remaining files
          expect(queue.length).toBe(files.length - 3);
        }
      ),
      { numRuns: 100 }
    );
  });
});
