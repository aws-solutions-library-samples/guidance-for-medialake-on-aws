import { describe, expect, it } from 'vitest';
import {
  connectorTypePage,
  deleteSourceNoteKey,
  sourcesKeys,
  webhookWords,
  type DeleteNoteSubject,
} from '../typePages';

describe('connectorTypePage', () => {
  it.each(['s3', 'tams', 'a-type-nobody-registered', '', null, undefined])(
    'keeps the generic page for %s',
    (type) => {
      expect(connectorTypePage(type)).toEqual({ overview: 'default', sources: 'default' });
    }
  );

  it('gives Box its own sections under the shared overview, and its own Sources wording, and nothing else', () => {
    expect(connectorTypePage('box')).toEqual({ overview: 'box', sources: 'box' });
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

  it('offers no key rotation for a connector whose version declares a setup', () => {
    // Its sender is proven by a signed token, or its key is made on the setup panel. The
    // rule is read from the declaration, so the type name here is made up.
    const setup = { kind: 'git', path: 'c/', values: [], secrets: [], outputs: [] };
    expect(webhookWords('made-up', { setup })).toEqual({
      title: 'CONNECTORS.WEBHOOK.TITLE',
      rotatable: false,
    });
  });

  it('keeps key rotation for a connector whose declaration has no setup', () => {
    expect(webhookWords('made-up', {})).toEqual({
      title: 'CONNECTORS.WEBHOOK.TITLE',
      rotatable: true,
    });
    expect(webhookWords('made-up', null).rotatable).toBe(true);
  });

  it('words Box as Box webhooks with no key of its own to rotate', () => {
    expect(webhookWords('box')).toEqual({
      title: 'CONNECTORS.BOX.WEBHOOK.TITLE',
      rotatable: false,
    });
  });
});

describe('deleteSourceNoteKey', () => {
  it('keeps the S3 text for a connector with no source storage', () => {
    expect(deleteSourceNoteKey({})).toBe('CONNECTORS.DELETE_DIALOG.SOURCE_SAFE');
  });

  describe('a connector with a source storage that copies into a landing bucket', () => {
    const storage = { provider: 'made-up', bucket: 'src' };
    const setup = { kind: 'git', path: 'c/', values: [], secrets: [], outputs: [] };

    it('adds the line about the customer deployment when it has a landing bucket and its declaration is not known', () => {
      expect(
        deleteSourceNoteKey({ sourceStorage: storage, landingBucket: { name: 'ml-landing' } })
      ).toBe('CONNECTORS.DELETE_DIALOG.SOURCE_SAFE_LANDING');
    });

    it('adds the line when the declaration declares a setup', () => {
      expect(
        deleteSourceNoteKey({
          sourceStorage: storage,
          landingBucket: { name: 'ml-landing' },
          declaration: { declared: true, setup },
        } as unknown as DeleteNoteSubject)
      ).toBe('CONNECTORS.DELETE_DIALOG.SOURCE_SAFE_LANDING');
    });

    it('adds the line when the landing bucket is not made yet but a setup is declared', () => {
      expect(
        deleteSourceNoteKey({
          sourceStorage: storage,
          declaration: { declared: true, setup },
        } as unknown as DeleteNoteSubject)
      ).toBe('CONNECTORS.DELETE_DIALOG.SOURCE_SAFE_LANDING');
    });

    it('leaves the line out when the declaration is known and has no setup', () => {
      expect(
        deleteSourceNoteKey({
          sourceStorage: storage,
          landingBucket: { name: 'ml-landing' },
          declaration: { declared: true },
        } as unknown as DeleteNoteSubject)
      ).toBe('CONNECTORS.DELETE_DIALOG.SOURCE_SAFE_LANDING_KEPT');
    });

    it('a landing bucket without a source storage keeps the S3 text', () => {
      expect(deleteSourceNoteKey({ landingBucket: { name: 'ml-landing' } })).toBe(
        'CONNECTORS.DELETE_DIALOG.SOURCE_SAFE'
      );
    });

    it('a source storage with neither landing bucket nor setup keeps the S3 text', () => {
      expect(deleteSourceNoteKey({ sourceStorage: storage })).toBe(
        'CONNECTORS.DELETE_DIALOG.SOURCE_SAFE'
      );
    });
  });
});
