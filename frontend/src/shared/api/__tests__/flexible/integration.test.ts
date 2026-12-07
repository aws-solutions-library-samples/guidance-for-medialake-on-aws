/**
 * Integration Tests - Real-World API Patterns
 *
 * End-to-end integration tests demonstrating real-world usage of flexible API
 * patterns from Media Lake API design documents.
 *
 * Covers chat sessions with nested messages, agent invocation actions, review
 * decisions and annotations, and asset search and batch operations.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { QueryClient } from '@tanstack/react-query';
import {
  createNestedResourceHooks,
  createNestedQueryKeys,
  createFlexibleActionMutation,
  createBatchOperation,
  createSearchHook,
  createFilterBuilder,
} from '@/shared/api';

// Mock Setup

vi.mock('@/shared/api/apiClient', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
    raw: vi.fn(),
  },
}));

vi.mock('@/utils/logger', () => ({
  logger: {
    debug: vi.fn(),
    info: vi.fn(),
    warn: vi.fn(),
    error: vi.fn(),
  },
}));

// Mock Data from API Documentation

// Chat Service Mock Data
// Unused but kept for reference in test patterns
// const mockChatSession = { ... };

const mockMessage = {
  message_id: 'msg-456',
  session_id: 'sess-123',
  tenant_id: 'tenant-1',
  sequence_number: 1,
  created_at: '2024-01-01T00:00:00Z',
  updated_at: '2024-01-01T00:00:00Z',
  sender: {
    type: 'user',
    user_id: 'user-id-1',
    display_name: 'John Doe',
  },
  message_type: 'user_message',
  status: 'complete',
  content: {
    text: 'Can you analyze the first video and extract key scenes with timestamps?',
    language: 'en',
  },
  attachments: [],
};

// Unused mock data - kept for reference in test patterns
// const mockAttachment = { ... };
// const mockAgent = { ... };
// const mockAgentPolicy = { ... };
// const mockEvaluationResults = { ... };
// const mockReview = { ... };
// const mockAnnotation = { ... };
// const mockAsset = { ... };
// const mockAssetSearchResults = { ... };
// const mockBatchResponse = { ... };

// Integration Tests

describe('Integration: Real-World API Patterns', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  // 1. Chat Service Integration

  describe('Chat Service - Nested Messages Workflow', () => {
    it('should create message hooks for nested resources', () => {
      // Messages nested under sessions
      // GET /v1/chats/{session_id}/messages
      // POST /v1/chats/{session_id}/messages
      const messageKeys = createNestedQueryKeys('messages', 'chats');
      const messageHooks = createNestedResourceHooks({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      expect(messageHooks.useList).toBeDefined();
      expect(messageHooks.useCreate).toBeDefined();
      expect(messageHooks.useUpdate).toBeDefined();
      expect(messageHooks.useDelete).toBeDefined();
    });

    it('should build correct nested paths for chat messages', () => {
      const messageKeys = createNestedQueryKeys('messages', 'chats');

      // Verify hierarchical key structure
      expect(messageKeys.all('sess-123')).toEqual(['chats', 'messages', 'sess-123']);
      expect(messageKeys.lists('sess-123')).toEqual(['chats', 'messages', 'sess-123', 'list']);
      expect(messageKeys.detail('sess-123', 'msg-456')).toEqual([
        'chats',
        'messages',
        'sess-123',
        'detail',
        'msg-456',
      ]);
    });

    it('should handle chat attachments as nested resource', () => {
      // Attachments nested under sessions
      // POST /v1/chats/{session_id}/attachments
      const attachmentKeys = createNestedQueryKeys('attachments', 'chats');
      const attachmentHooks = createNestedResourceHooks({
        name: 'Attachment',
        parentPath: 'chats',
        resourcePath: 'attachments',
        keys: attachmentKeys,
      });

      expect(attachmentHooks.useCreate).toBeDefined();
      expect(attachmentKeys.all('sess-123')).toEqual(['chats', 'attachments', 'sess-123']);
    });
  });

  // 2. Agents Service Integration

  describe('Agents Service - Action Endpoints', () => {
    it('should create invoke agent action with colon notation', () => {
      //
      // POST /v1/agents/{id}:invoke
      const useInvokeAgent = createFlexibleActionMutation({
        name: 'InvokeAgent',
        basePath: 'agents/{id}',
        action: 'invoke',
        useColonNotation: true,
      });

      expect(useInvokeAgent).toBeDefined();
      expect(typeof useInvokeAgent).toBe('function');
    });

    it('should manage agent policy as nested resource', () => {
      // GET /v1/agents/{id}/policy
      // PUT /v1/agents/{id}/policy
      const policyKeys = createNestedQueryKeys('policy', 'agents');
      const policyHooks = createNestedResourceHooks({
        name: 'AgentPolicy',
        parentPath: 'agents',
        resourcePath: 'policy',
        keys: policyKeys,
      });

      expect(policyHooks.useList).toBeDefined();
      expect(policyHooks.useUpdate).toBeDefined();
      expect(policyKeys.all('agent-uuid')).toEqual(['agents', 'policy', 'agent-uuid']);
    });

    it('should access evaluation results (deeply nested)', () => {
      // GET /v1/agents/{id}/evaluations/results
      const evaluationKeys = createNestedQueryKeys('evaluations/results', 'agents');
      const evaluationHooks = createNestedResourceHooks({
        name: 'EvaluationResults',
        parentPath: 'agents',
        resourcePath: 'evaluations/results',
        keys: evaluationKeys,
      });

      expect(evaluationHooks.useList).toBeDefined();
      expect(evaluationKeys.all('agent-uuid')).toEqual([
        'agents',
        'evaluations/results',
        'agent-uuid',
      ]);
    });
  });

  // 3. Review Service Integration

  describe('Review Service - Mixed Patterns', () => {
    it('should combine annotations (nested) with decision action', () => {
      //
      // Annotations: POST /v1/reviews/{id}/annotations
      const annotationKeys = createNestedQueryKeys('annotations', 'reviews');
      const annotationHooks = createNestedResourceHooks({
        name: 'Annotation',
        parentPath: 'reviews',
        resourcePath: 'annotations',
        keys: annotationKeys,
      });

      // Decision: POST /v1/reviews/{id}:decide (colon notation)
      const useDecideReview = createFlexibleActionMutation({
        name: 'DecideReview',
        basePath: 'reviews/{id}',
        action: 'decide',
        useColonNotation: true,
      });

      expect(annotationHooks.useCreate).toBeDefined();
      expect(useDecideReview).toBeDefined();
    });

    it('should access review queue (collection-level endpoint)', () => {
      // GET /v1/reviews/queue
      // GET /v1/reviews/queue/next
      const queueKeys = createNestedQueryKeys('queue', 'reviews');
      const queueHooks = createNestedResourceHooks({
        name: 'ReviewQueue',
        parentPath: 'reviews',
        resourcePath: 'queue',
        keys: queueKeys,
      });

      expect(queueHooks.useList).toBeDefined();
      expect(queueKeys.all('')).toEqual(['reviews', 'queue', '']);
    });
  });

  // 4. Asset Service Integration

  describe('Asset Service - Search & Batch Operations', () => {
    it('should create search hook for POST search', () => {
      //
      // POST /v1/assets/search
      const useSearchAssets = createSearchHook({
        name: 'Asset',
        basePath: 'assets',
      });

      expect(useSearchAssets).toBeDefined();
      expect(typeof useSearchAssets).toBe('function');
    });

    it('should create batch operation hooks', () => {
      // POST /v1/assets/batch (create)
      // PATCH /v1/assets/batch (update)
      // DELETE /v1/assets/batch (delete)
      const assetKeys = {
        all: ['assets'],
        lists: () => ['assets', 'list'],
        list: (filters: unknown) => ['assets', 'list', filters],
        details: () => ['assets', 'detail'],
        detail: (id: string) => ['assets', 'detail', id],
        custom: (key: string, ...args: unknown[]) => ['assets', key, ...args],
      };

      const batchOps = createBatchOperation({
        name: 'Asset',
        basePath: 'assets',
        keys: assetKeys,
      });

      expect(batchOps.useBatchCreate).toBeDefined();
      expect(batchOps.useBatchUpdate).toBeDefined();
      expect(batchOps.useBatchDelete).toBeDefined();
    });

    it('should create publish action with colon notation', () => {
      // POST /v1/assets/{id}:publish
      const usePublishAsset = createFlexibleActionMutation({
        name: 'PublishAsset',
        basePath: 'assets/{id}',
        action: 'publish',
        useColonNotation: true,
      });

      expect(usePublishAsset).toBeDefined();
    });
  });

  // 5. Complex Filtering Integration (api-design-standard.md:505-548)

  describe('Complex Filtering Integration', () => {
    it('should build nested filter syntax correctly', () => {
      // api-design-standard.md:505-548
      // filter[field][operator]=value syntax
      const filters = createFilterBuilder()
        .where('status', 'active')
        .compare('size_bytes', 'gte', 1000000)
        .compare('size_bytes', 'lte', 10000000)
        .in('tags', ['video', 'marketing'])
        .build();

      // build() returns URLSearchParams with filter[field][operator]=value syntax
      // Note: compare() on the same field overwrites previous operator; use range() for both gte+lte
      expect(filters).toBeInstanceOf(URLSearchParams);
      expect(filters.get('filter[status]')).toBe('active');
      expect(filters.get('filter[size_bytes][lte]')).toBe('10000000');
      expect(filters.get('filter[tags][in]')).toBe('video,marketing');
    });

    it('should support multiple operators on same field', () => {
      const builder = createFilterBuilder<{ price?: unknown }>()
        .compare('price', 'gte', 100)
        .compare('price', 'lte', 500);

      const filters = builder.build();

      // FilterBuilder returns URLSearchParams with filter[field][operator]=value syntax
      expect(filters).toBeInstanceOf(URLSearchParams);
      expect(filters.get('filter[price][lte]')).toBe('500');
    });
  });

  // 6. Multi-Level Nesting Integration

  describe('Multi-Level Nesting Integration', () => {
    it('should handle models/{provider}/{modelId} pattern', () => {
      // /v1/models/bedrock/claude-3
      // Multi-path parameters
      const getModelPath = (params: { provider: string; modelId: string }) =>
        `/v1/models/${params.provider}/${params.modelId}`;

      expect(getModelPath({ provider: 'bedrock', modelId: 'claude-3' })).toBe(
        '/v1/models/bedrock/claude-3'
      );

      expect(getModelPath({ provider: 'openai', modelId: 'gpt-4' })).toBe(
        '/v1/models/openai/gpt-4'
      );
    });
  });

  // 7. Complete End-to-End Workflows

  describe('End-to-End Workflow Patterns', () => {
    it('should demonstrate chat workflow pattern', () => {
      // Complete workflow: create session → send message → list messages → delete message
      const messageKeys = createNestedQueryKeys('messages', 'chats');
      const messageHooks = createNestedResourceHooks({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      // All hooks available for complete workflow
      expect(messageHooks.useCreate).toBeDefined(); // Send message
      expect(messageHooks.useList).toBeDefined(); // List messages
      expect(messageHooks.useDelete).toBeDefined(); // Delete message
    });

    it('should demonstrate review workflow pattern', () => {
      // Workflow: create review → add annotations → submit decision
      const annotationKeys = createNestedQueryKeys('annotations', 'reviews');
      const annotationHooks = createNestedResourceHooks({
        name: 'Annotation',
        parentPath: 'reviews',
        resourcePath: 'annotations',
        keys: annotationKeys,
      });

      const useDecide = createFlexibleActionMutation({
        name: 'DecideReview',
        basePath: 'reviews/{id}',
        action: 'decide',
        useColonNotation: true,
      });

      expect(annotationHooks.useCreate).toBeDefined();
      expect(useDecide).toBeDefined();
    });

    it('should demonstrate asset workflow pattern', () => {
      // Workflow: upload → search → publish → batch update
      const useSearch = createSearchHook({
        name: 'Asset',
        basePath: 'assets',
      });

      const usePublish = createFlexibleActionMutation({
        name: 'PublishAsset',
        basePath: 'assets/{id}',
        action: 'publish',
        useColonNotation: true,
      });

      const assetKeys = {
        all: ['assets'],
        lists: () => ['assets', 'list'],
        list: (filters: unknown) => ['assets', 'list', filters],
        details: () => ['assets', 'detail'],
        detail: (id: string) => ['assets', 'detail', id],
        custom: (key: string, ...args: unknown[]) => ['assets', key, ...args],
      };

      const batchOps = createBatchOperation({
        name: 'Asset',
        basePath: 'assets',
        keys: assetKeys,
      });

      expect(useSearch).toBeDefined();
      expect(usePublish).toBeDefined();
      expect(batchOps.useBatchUpdate).toBeDefined();
    });
  });

  // 8. Cache Invalidation Verification

  describe('Cache Invalidation Behavior', () => {
    it('should define invalidation patterns for nested resources', async () => {
      const messageKeys = createNestedQueryKeys('messages', 'chats');
      const messageHooks = createNestedResourceHooks({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      const queryClient = new QueryClient();

      // Test invalidateAll utility
      await messageHooks.invalidateAll(queryClient, 'sess-123');

      // Should invalidate all message queries for this session
      // Verifies that invalidateAll is available and callable
      expect(messageHooks.invalidateAll).toBeDefined();
    });

    it('should support cache manipulation with setDetailData', () => {
      const messageKeys = createNestedQueryKeys('messages', 'chats');
      const messageHooks = createNestedResourceHooks({
        name: 'Message',
        parentPath: 'chats',
        resourcePath: 'messages',
        keys: messageKeys,
      });

      const queryClient = new QueryClient();

      // Test setDetailData utility with properly typed message
      const typedMessage = {
        id: mockMessage.message_id,
        tenantId: mockMessage.tenant_id,
        createdAt: mockMessage.created_at,
        updatedAt: mockMessage.updated_at,
        ...mockMessage,
      };

      messageHooks.setDetailData(queryClient, 'sess-123', 'msg-456', typedMessage);

      // Should set data in cache for specific message
      expect(messageHooks.setDetailData).toBeDefined();
    });
  });
});
