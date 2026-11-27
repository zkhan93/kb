import { describe, expect, it } from 'vitest';
import { formatScope, isUnder, parseScope, sha256Of } from './kb.client.js';

describe('parseScope', () => {
  it('splits "<source>:<path>" and normalises the path', () => {
    expect(parseScope('nextcloud:/Medical/Ammi')).toEqual({ sourceId: 'nextcloud', path: '/Medical/Ammi' });
    expect(parseScope('nextcloud:Medical//Ammi/')).toEqual({ sourceId: 'nextcloud', path: '/Medical/Ammi' });
    expect(parseScope('nextcloud:/')).toEqual({ sourceId: 'nextcloud', path: '/' });
  });

  it('rejects a bare path', () => {
    expect(() => parseScope('/Medical/Ammi')).toThrow();
  });

  it('round-trips with formatScope', () => {
    expect(formatScope(parseScope('oc:/Family/Abbu'))).toBe('oc:/Family/Abbu');
  });
});

describe('isUnder', () => {
  it('matches the folder and its descendants only, case-sensitively', () => {
    expect(isUnder('/Medical/Ammi/2025/a.pdf', '/Medical/Ammi')).toBe(true);
    expect(isUnder('/Medical/Ammi', '/Medical/Ammi/')).toBe(true);
    expect(isUnder('/Medical/Ammijan/a.pdf', '/Medical/Ammi')).toBe(false);
    expect(isUnder('/medical/ammi/a.pdf', '/Medical/Ammi')).toBe(false);
    expect(isUnder('/anything', '/')).toBe(true);
  });
});

describe('sha256Of', () => {
  it('strips kb\'s algorithm prefix', () => {
    expect(sha256Of('sha256:abc')).toBe('abc');
    expect(sha256Of('abc')).toBe('abc');
  });
});
