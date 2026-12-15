import { describe, expect, it } from 'vitest';
import { connectorTypePage, deleteSourceNoteKey, sourcesKeys, webhookWords } from '../typePages';

describe('connectorTypePage', () => {
  it.each(['s3', 'tams', 'a-type-nobody-registered', '', null, undefined])(
    'keeps the generic page for %s',
    (type) => {
      expect(connectorTypePage(type)).toEqual({
        overview: 'default',
        sources: 'default',
        deleteSourceNote: 'default',
      });
    }
  );

  it('gives Box its own overview and Sources wording', () => {
    expect(connectorTypePage('box')).toEqual({
      overview: 'box',
      sources: 'box',
      deleteSourceNote: 'copies',
    });
  });
});

describe('sourcesKeys', () => {
  it('keeps the live-source wording and columns for S3, TAMS and unknown types', () => {
    for (const type of ['s3', 'tams', 'other', undefined]) {
      const keys = sourcesKeys(type);
      expect(keys.title).toBe('CONNECTORS.SOURCES.TITLE');
      expect(keys.desc).toBe('CONNECTORS.SOURCES.DESC');
      expect(keys.liveColumns).toBe(true);
    }
  });

  it('words Box as watched folders with no live columns', () => {
    const keys = sourcesKeys('box');
    expect(keys.title).toBe('CONNECTORS.BOX.SOURCES.TITLE');
    expect(keys.tab).toBe('CONNECTORS.BOX.SOURCES.TAB');
    expect(keys.liveColumns).toBe(false);
  });
});

describe('webhookWords', () => {
  it.each(['s3', 'tams', 'other', undefined, null])('keeps the store webhook for %s', (type) => {
    expect(webhookWords(type)).toEqual({ title: 'CONNECTORS.WEBHOOK.TITLE', rotatable: true });
  });

  it('words Box as Box webhooks with no key of its own to rotate', () => {
    expect(webhookWords('box')).toEqual({
      title: 'CONNECTORS.BOX.WEBHOOK.TITLE',
      rotatable: false,
    });
  });
});

describe('deleteSourceNoteKey', () => {
  it.each(['s3', 'tams', 'other', undefined, null])('keeps the S3 text for %s', (type) => {
    expect(deleteSourceNoteKey(type)).toBe('CONNECTORS.DELETE_DIALOG.SOURCE_SAFE');
  });

  it('words Box as files in Box that are never touched', () => {
    expect(deleteSourceNoteKey('box')).toBe('CONNECTORS.BOX.DELETE_DIALOG.SOURCE_SAFE');
  });
});
