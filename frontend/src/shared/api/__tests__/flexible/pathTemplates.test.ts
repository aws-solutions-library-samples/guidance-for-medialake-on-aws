/**
 * Path Template Tests
 *
 * Tests for path template parsing and resolution utilities.
 */

import { describe, it, expect } from 'vitest';
import {
  parsePath,
  resolvePath,
  validatePathParams,
  extractParams,
  hasParams,
  buildPath,
  normalizePath,
} from '@/shared/api/pathTemplates';
import type { PathParams } from '@/shared/api/types';

describe('pathTemplates', () => {
  describe('parsePath()', () => {
    it('should parse template without parameters', () => {
      const result = parsePath('/assets');

      expect(result).toEqual({
        template: '/assets',
        segments: [{ type: 'static', value: '/assets' }],
        params: [],
      });
    });

    it('should parse template with single parameter', () => {
      const result = parsePath('/assets/{id}');

      expect(result.template).toBe('/assets/{id}');
      expect(result.params).toEqual(['id']);
      expect(result.segments).toHaveLength(2);
      expect(result.segments[0]).toEqual({ type: 'static', value: '/assets/' });
      expect(result.segments[1]).toEqual({ type: 'param', name: 'id', required: true });
    });

    it('should parse template with multiple parameters', () => {
      const result = parsePath('/chats/{sessionId}/messages/{messageId}');

      expect(result.params).toEqual(['sessionId', 'messageId']);
      expect(result.segments).toHaveLength(4);
      expect(result.segments[0]).toEqual({ type: 'static', value: '/chats/' });
      expect(result.segments[1]).toEqual({ type: 'param', name: 'sessionId', required: true });
      expect(result.segments[2]).toEqual({ type: 'static', value: '/messages/' });
      expect(result.segments[3]).toEqual({ type: 'param', name: 'messageId', required: true });
    });

    it('should parse template with parameter at start', () => {
      const result = parsePath('{orgId}/teams/{teamId}');

      expect(result.params).toEqual(['orgId', 'teamId']);
      expect(result.segments).toHaveLength(3);
      expect(result.segments[0]).toEqual({ type: 'param', name: 'orgId', required: true });
    });

    it('should parse template with parameter at end', () => {
      const result = parsePath('/users/{userId}');

      expect(result.params).toEqual(['userId']);
      expect(result.segments).toHaveLength(2);
    });

    it('should throw on unclosed parameter', () => {
      expect(() => parsePath('/assets/{id')).toThrow('unclosed parameter');
    });

    it('should throw on unexpected closing brace', () => {
      expect(() => parsePath('/assets/}id')).toThrow("unexpected '}'");
    });

    it('should throw on empty parameter name', () => {
      expect(() => parsePath('/assets/{}')).toThrow('empty parameter name');
    });

    it('should handle consecutive parameters', () => {
      const result = parsePath('/{org}/{team}');

      expect(result.params).toEqual(['org', 'team']);
      expect(result.segments).toHaveLength(4);
    });
  });

  describe('resolvePath()', () => {
    it('should resolve string template without parameters', () => {
      const result = resolvePath('/assets', {});

      expect(result).toBe('/assets');
    });

    it('should resolve string template with single parameter', () => {
      const result = resolvePath('/assets/{id}', { id: '123' });

      expect(result).toBe('/assets/123');
    });

    it('should resolve string template with multiple parameters', () => {
      const result = resolvePath('/chats/{sessionId}/messages/{messageId}', {
        sessionId: 'sess-123',
        messageId: 'msg-456',
      });

      expect(result).toBe('/chats/sess-123/messages/msg-456');
    });

    it('should resolve string template with numeric parameters', () => {
      const result = resolvePath('/items/{id}', { id: 123 });

      expect(result).toBe('/items/123');
    });

    it('should resolve function template', () => {
      const template = (params: PathParams) => `/models/${params.provider}/${params.modelId}`;
      const result = resolvePath(template, { provider: 'openai', modelId: 'gpt-4' });

      expect(result).toBe('/models/openai/gpt-4');
    });

    it('should throw on missing required parameter', () => {
      expect(() => resolvePath('/assets/{id}', {})).toThrow('Missing required path parameters: id');
    });

    it('should throw on null parameter value', () => {
      expect(() => resolvePath('/assets/{id}', { id: null as unknown as string })).toThrow(
        'Missing required path parameters: id'
      );
    });

    it('should throw on undefined parameter value', () => {
      expect(() => resolvePath('/assets/{id}', { id: undefined })).toThrow(
        'Missing required path parameters: id'
      );
    });

    it('should throw if function template returns non-string', () => {
      const badTemplate = () => 123 as unknown as string;

      expect(() => resolvePath(badTemplate, {})).toThrow(
        'Path template function must return a string'
      );
    });

    it('should handle extra parameters gracefully', () => {
      const result = resolvePath('/assets/{id}', { id: '123', extra: 'ignored' });

      expect(result).toBe('/assets/123');
    });
  });

  describe('validatePathParams()', () => {
    it('should pass with all required parameters', () => {
      expect(() => validatePathParams(['id'], { id: '123' })).not.toThrow();
    });

    it('should pass with multiple required parameters', () => {
      expect(() =>
        validatePathParams(['sessionId', 'messageId'], {
          sessionId: 'sess-123',
          messageId: 'msg-456',
        })
      ).not.toThrow();
    });

    it('should pass with numeric parameter values', () => {
      expect(() => validatePathParams(['id'], { id: 123 })).not.toThrow();
    });

    it('should throw on missing parameter', () => {
      expect(() => validatePathParams(['id'], {})).toThrow('Missing required path parameters: id');
    });

    it('should throw on null parameter', () => {
      expect(() => validatePathParams(['id'], { id: null as unknown as string })).toThrow(
        'Missing required path parameters: id'
      );
    });

    it('should throw on undefined parameter', () => {
      expect(() => validatePathParams(['id'], { id: undefined })).toThrow(
        'Missing required path parameters: id'
      );
    });

    it('should throw on empty string parameter', () => {
      expect(() => validatePathParams(['id'], { id: '' })).toThrow(
        'Missing required path parameters: id'
      );
    });

    it('should throw with multiple missing parameters', () => {
      expect(() => validatePathParams(['id', 'sessionId'], { other: 'value' })).toThrow(
        'Missing required path parameters: id, sessionId'
      );
    });

    it('should list required and provided parameters in error', () => {
      try {
        validatePathParams(['id', 'sessionId'], { other: 'value' });
        expect.fail('Should have thrown');
      } catch (error) {
        expect((error as Error).message).toContain('Required: [id, sessionId]');
        expect((error as Error).message).toContain('Provided: [other]');
      }
    });

    it('should handle empty required array', () => {
      expect(() => validatePathParams([], {})).not.toThrow();
    });
  });

  describe('extractParams()', () => {
    it('should extract parameters from simple template', () => {
      const result = extractParams('/assets/{id}');

      expect(result).toEqual(['id']);
    });

    it('should extract multiple parameters', () => {
      const result = extractParams('/chats/{sessionId}/messages/{messageId}');

      expect(result).toEqual(['sessionId', 'messageId']);
    });

    it('should return empty array for template without parameters', () => {
      const result = extractParams('/assets');

      expect(result).toEqual([]);
    });

    it('should extract parameters in order', () => {
      const result = extractParams('/{first}/{second}/{third}');

      expect(result).toEqual(['first', 'second', 'third']);
    });
  });

  describe('hasParams()', () => {
    it('should return true for template with parameters', () => {
      expect(hasParams('/assets/{id}')).toBe(true);
    });

    it('should return false for template without parameters', () => {
      expect(hasParams('/assets')).toBe(false);
    });

    it('should return true for template with multiple parameters', () => {
      expect(hasParams('/chats/{sessionId}/messages/{messageId}')).toBe(true);
    });

    it('should return false for empty string', () => {
      expect(hasParams('')).toBe(false);
    });

    it('should return false for string with only opening brace', () => {
      expect(hasParams('/assets/{incomplete')).toBe(false);
    });

    it('should return false for string with only closing brace', () => {
      expect(hasParams('/assets/incomplete}')).toBe(false);
    });
  });

  describe('buildPath()', () => {
    it('should build path with all parameters', () => {
      const result = buildPath('/assets/{id}', { id: '123' });

      expect(result).toBe('/assets/123');
    });

    it('should return undefined if parameter is missing', () => {
      const result = buildPath('/assets/{id}', {});

      expect(result).toBeUndefined();
    });

    it('should return path if no parameters needed', () => {
      const result = buildPath('/assets', {});

      expect(result).toBe('/assets');
    });

    it('should return undefined if any required parameter is missing', () => {
      const result = buildPath('/chats/{sessionId}/messages/{messageId}', {
        sessionId: 'sess-123',
      });

      expect(result).toBeUndefined();
    });

    it('should build path with all parameters provided', () => {
      const result = buildPath('/chats/{sessionId}/messages/{messageId}', {
        sessionId: 'sess-123',
        messageId: 'msg-456',
      });

      expect(result).toBe('/chats/sess-123/messages/msg-456');
    });

    it('should handle null parameter gracefully', () => {
      const result = buildPath('/assets/{id}', { id: null as unknown as string });

      expect(result).toBeUndefined();
    });
  });

  describe('normalizePath()', () => {
    it('should remove duplicate slashes', () => {
      expect(normalizePath('/chats//123')).toBe('/chats/123');
    });

    it('should remove multiple duplicate slashes', () => {
      expect(normalizePath('/chats///123////messages')).toBe('/chats/123/messages');
    });

    it('should add leading slash', () => {
      expect(normalizePath('chats/123')).toBe('/chats/123');
    });

    it('should remove trailing slash', () => {
      expect(normalizePath('/chats/123/')).toBe('/chats/123');
    });

    it('should keep root slash', () => {
      expect(normalizePath('/')).toBe('/');
    });

    it('should handle multiple trailing slashes', () => {
      expect(normalizePath('/chats/123///')).toBe('/chats/123');
    });

    it('should handle path already normalized', () => {
      expect(normalizePath('/chats/123/messages')).toBe('/chats/123/messages');
    });

    it('should handle empty path', () => {
      expect(normalizePath('')).toBe('/');
    });

    it('should normalize complex path', () => {
      expect(normalizePath('//chats///123//messages//')).toBe('/chats/123/messages');
    });
  });

  describe('Integration: Complex path resolution', () => {
    it('should handle nested resource paths', () => {
      const template = '/orgs/{orgId}/teams/{teamId}/members/{memberId}';
      const params = { orgId: 'org-1', teamId: 'team-2', memberId: 'user-3' };

      const result = resolvePath(template, params);

      expect(result).toBe('/orgs/org-1/teams/team-2/members/user-3');
    });

    it('should handle path template functions with complex logic', () => {
      const template = (params: PathParams) => {
        const base = `/models/${params.provider}`;
        const model = params.modelId ? `/${params.modelId}` : '';
        return `${base}${model}`;
      };

      const result1 = resolvePath(template, { provider: 'openai', modelId: 'gpt-4' });
      expect(result1).toBe('/models/openai/gpt-4');

      const result2 = resolvePath(template, { provider: 'anthropic' });
      expect(result2).toBe('/models/anthropic');
    });

    it('should validate and resolve in sequence', () => {
      const template = '/chats/{sessionId}/messages';
      const params = { sessionId: 'sess-123' };

      // Validate
      const extracted = extractParams(template);
      expect(() => validatePathParams(extracted, params)).not.toThrow();

      // Resolve
      const result = resolvePath(template, params);
      expect(result).toBe('/chats/sess-123/messages');
    });
  });
});
