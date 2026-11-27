import { describe, expect, it } from 'vitest';
import { isScannable, sniffMime } from './files.js';

describe('isScannable', () => {
  it('accepts documents and photos, ignores everything else', () => {
    expect(isScannable('Lab 2025.PDF')).toBe(true);
    expect(isScannable('IMG_0042.heic')).toBe(true);
    expect(isScannable('notes.docx')).toBe(false);
    expect(isScannable('README')).toBe(false);
  });
});

describe('sniffMime', () => {
  it('detects types from magic bytes, ignoring what the server claims', () => {
    expect(sniffMime(Buffer.from('%PDF-1.7 ...'), 'application/octet-stream')).toBe('application/pdf');
    expect(sniffMime(Buffer.from([0xff, 0xd8, 0xff, 0xe0, 0, 0]), '')).toBe('image/jpeg');
    expect(sniffMime(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a]), '')).toBe('image/png');
    expect(sniffMime(Buffer.concat([Buffer.from([0, 0, 0, 0x18]), Buffer.from('ftypheic')]), '')).toBe('image/heic');
  });

  it('falls back to the reported type when unknown', () => {
    expect(sniffMime(Buffer.from('hello'), 'text/plain')).toBe('text/plain');
  });
});
