import { describe, expect, it } from 'vitest';
import { loadConfig } from './config.js';

const valid = {
  KB_URL: 'http://kb:8000',
  KB_TOKEN: 'kbapp_abc',
  APP_PASSWORD: 'long-enough',
  JWT_SECRET: 'x'.repeat(32),
};

describe('loadConfig', () => {
  it('accepts the minimum and fills defaults', () => {
    const c = loadConfig({ ...valid });
    expect(c).toMatchObject({ PORT: 3000, AI_PROVIDER: 'claude', SCAN_INTERVAL_SECONDS: 60, MCP_TOKEN: '' });
  });

  it('names every problem at once', () => {
    expect(() => loadConfig({ KB_URL: 'not a url', KB_TOKEN: 'sk-ant-123', APP_PASSWORD: 'short', JWT_SECRET: 'short' })).toThrow(
      /KB_URL[\s\S]*KB_TOKEN: KB_TOKEN must be a kb app token[\s\S]*APP_PASSWORD[\s\S]*JWT_SECRET/,
    );
  });

  it('refuses a short MCP token but allows none', () => {
    expect(() => loadConfig({ ...valid, MCP_TOKEN: 'short' })).toThrow(/MCP_TOKEN/);
    expect(loadConfig({ ...valid, MCP_TOKEN: '' }).MCP_TOKEN).toBe('');
  });
});
