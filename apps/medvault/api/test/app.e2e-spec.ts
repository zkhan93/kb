import type { INestApplication } from '@nestjs/common';
import { NestFactory } from '@nestjs/core';
import pg from 'pg';
import request from 'supertest';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { FakeKb } from './fake-kb.js';

/**
 * The real API against a real Postgres and a fake kb. Needs TEST_DATABASE_URL: a Postgres
 * role that may create databases (each run gets its own, dropped afterwards), e.g.
 *   docker run -d --rm -p 55433:5432 -e POSTGRES_PASSWORD=test postgres:17-alpine
 *   TEST_DATABASE_URL=postgres://postgres:test@localhost:55433/postgres npm run test:e2e
 */
const ADMIN_URL = process.env.TEST_DATABASE_URL;
if (!ADMIN_URL && process.env.CI) throw new Error('TEST_DATABASE_URL must be set in CI');

const PASSWORD = 'test-password';
const MCP_TOKEN = 'mcp-test-token-0123456789abcdef';

const output = (over: { title?: string; hba1c?: number } = {}) => ({
  document: {
    doc_type: 'lab_report',
    title: over.title ?? 'HbA1c',
    date: '2026-03-01',
    provider: 'City Lab',
    patient_name: 'Ammi Khan',
    summary: 'HbA1c slightly high.',
  },
  observations: [
    {
      name: 'Glycated haemoglobin',
      canonical_name: 'HbA1c',
      loinc: null,
      category: 'lab',
      value: over.hba1c ?? 6.4,
      value_text: null,
      unit: '%',
      ref_low: 4,
      ref_high: 5.6,
      ref_text: '4.0-5.6',
      flag: 'high',
      date: null,
      page: 1,
    },
  ],
  medications: [],
  conditions: [],
  allergies: [],
  immunizations: [],
});

/** Retries an assertion while background work (person sync) settles. */
async function eventually<T>(fn: () => Promise<T>, ms = 5000): Promise<T> {
  const until = Date.now() + ms;
  for (;;) {
    try {
      return await fn();
    } catch (err) {
      if (Date.now() > until) throw err;
      await new Promise((r) => setTimeout(r, 50));
    }
  }
}

describe.skipIf(!ADMIN_URL)('MedVault against kb', () => {
  const kb = new FakeKb();
  const dbName = `medvault_test_${process.pid}_${Date.now()}`;
  let app: INestApplication;
  let auth: string;
  let personId: number;
  let profile: string;
  let lipidsKbId: string;
  let hba1cKbId: string;

  const http = () => request(app.getHttpServer());
  const get = (path: string) => http().get(`/api${path}`).set('Authorization', auth);
  const post = (path: string, body?: object) => http().post(`/api${path}`).set('Authorization', auth).send(body);
  const patch = (path: string, body: object) => http().patch(`/api${path}`).set('Authorization', auth).send(body);
  const scan = () => post('/scan').expect(201);
  const documents = async () => (await get(`/people/${personId}/documents`).expect(200)).body as any[];

  beforeAll(async () => {
    await kb.start();
    const admin = new pg.Client({ connectionString: ADMIN_URL });
    await admin.connect();
    await admin.query(`create database ${dbName}`);
    await admin.end();
    const dbUrl = new URL(ADMIN_URL!);
    dbUrl.pathname = `/${dbName}`;

    // Every setting explicitly, so a developer's api/.env can't leak in.
    Object.assign(process.env, {
      DATABASE_URL: dbUrl.toString(),
      KB_URL: kb.url,
      KB_TOKEN: kb.token,
      SCAN_INTERVAL_SECONDS: '3600',
      AI_PROVIDER: 'mock',
      APP_PASSWORD: PASSWORD,
      JWT_SECRET: 'test-jwt-secret-that-is-at-least-32-chars',
      WEB_DIST: '',
      PUBLIC_URL: 'http://medvault.test',
      MCP_TOKEN,
    });
    const { AppModule } = await import('../src/app.module.js');
    app = await NestFactory.create(AppModule, { logger: ['error'] });
    app.setGlobalPrefix('api');
    await app.init();
  });

  afterAll(async () => {
    await app?.close();
    await kb.stop();
    if (!ADMIN_URL) return;
    const admin = new pg.Client({ connectionString: ADMIN_URL });
    await admin.connect();
    await admin.query(`drop database if exists ${dbName} with (force)`);
    await admin.end();
  });

  it('is healthy without signing in', async () => {
    await http().get('/api/health').expect(200, { ok: true });
  });

  it('refuses requests without a session, and a wrong password', async () => {
    await http().get('/api/people').expect(401);
    await http().post('/api/auth/login').send({ password: 'nope' }).expect(401);
    const res = await http().post('/api/auth/login').send({ password: PASSWORD }).expect(200);
    auth = `Bearer ${res.body.token}`;
    await get('/people').expect(200, []);
  });

  it('refuses folders outside what kb lets MedVault read', async () => {
    await post('/people', { name: 'Ammi', paths: ['nc:/Private'] }).expect(400);
    await post('/people', { name: 'Ammi', paths: ['other:/Medical'] }).expect(400);
    await post('/people', { name: 'Ammi', paths: ['/Medical'] }).expect(400);
  });

  it('registers a kb profile scoped to the person’s folder', async () => {
    const res = await post('/people', { name: 'Ammi Khan', paths: ['nc:/Medical/Ammi/'] }).expect(201);
    personId = res.body.id;
    expect(res.body.paths).toEqual(['nc:/Medical/Ammi']);
    profile = `medvault-p${personId}`;
    const p = await eventually(async () => kb.profile(profile) ?? Promise.reject(new Error('no profile yet')));
    expect(p.def.scope).toEqual([{ source_id: 'nc', path_prefix: '/Medical/Ammi' }]);
    expect(p.def.model.provider).toBe('mock');
    expect(p.def.inputs).toEqual(['pdf', 'images']);
  });

  it('tracks new files in scope and ignores others', async () => {
    hba1cKbId = kb.addFile('/Medical/Ammi/2026/hba1c.pdf', 'pdf-bytes-1').document_id;
    kb.addFile('/Medical/Ammi/notes.txt', 'not a scan', 'text/plain');
    kb.addFile('/Medical/Abbu/ecg.pdf', 'pdf-bytes-2');
    await scan();
    const docs = await documents();
    expect(docs).toHaveLength(1);
    expect(docs[0]).toMatchObject({ path: 'nc:/Medical/Ammi/2026/hba1c.pdf', originalName: 'hba1c.pdf', status: 'processing', missing: false });
  });

  it('applies kb’s result as findings', async () => {
    lipidsKbId = kb.addFile('/Medical/Ammi/lipids.pdf', 'pdf-bytes-3').document_id;
    await scan();
    kb.finish(lipidsKbId, profile, output({ title: 'Lipid profile' }));
    await scan();
    const doc = (await documents()).find((d) => d.originalName === 'lipids.pdf');
    expect(doc).toMatchObject({ status: 'ready', title: 'Lipid profile', docType: 'lab_report', docDate: '2026-03-01', stale: false });
    const detail = (await get(`/documents/${doc.id}`).expect(200)).body;
    expect(detail.findings.observations).toHaveLength(1);
    expect(detail.findings.observations[0]).toMatchObject({ canonicalName: 'HbA1c', value: 6.4, flag: 'high', page: 1 });
  });

  it('streams the original from kb', async () => {
    const doc = (await documents()).find((d) => d.originalName === 'lipids.pdf');
    const res = await get(`/documents/${doc.id}/file`).buffer(true).parse((r, cb) => {
      const chunks: Buffer[] = [];
      r.on('data', (c: Buffer) => chunks.push(c));
      r.on('end', () => cb(null, Buffer.concat(chunks)));
    }).expect(200);
    expect(res.headers['content-type']).toBe('application/pdf');
    expect(res.body.toString()).toBe('pdf-bytes-3');
  });

  it('keeps the document when a file is renamed, and reuses the result for a copy', async () => {
    const id = kb.addFile('/Medical/Ammi/scan001.pdf', 'pdf-bytes-4').document_id;
    await scan();
    kb.finish(id, profile, output({ title: 'Renamed later' }));
    kb.move(id, '/Medical/Ammi/2026/thyroid.pdf');
    await scan();
    let doc = (await documents()).find((d) => d.title === 'Renamed later');
    expect(doc).toMatchObject({ path: 'nc:/Medical/Ammi/2026/thyroid.pdf', missing: false, status: 'ready' });

    // The same bytes again under another name: one MedVault document, not two.
    kb.addFile('/Medical/Ammi/copy-of-thyroid.pdf', 'pdf-bytes-4');
    await scan();
    expect((await documents()).filter((d) => d.title === 'Renamed later')).toHaveLength(1);

    // Deleting the original leaves the copy: still present, at the copy's path.
    kb.remove(id);
    await scan();
    doc = (await documents()).find((d) => d.title === 'Renamed later');
    expect(doc).toMatchObject({ path: 'nc:/Medical/Ammi/copy-of-thyroid.pdf', missing: false });
  });

  it('marks a document missing when its file leaves the folder, and keeps its values', async () => {
    const id = kb.addFile('/Medical/Ammi/xray.jpg', 'jpeg-bytes', 'image/jpeg').document_id;
    await scan();
    kb.finish(id, profile, output({ title: 'Chest X-ray' }));
    await scan();
    kb.move(id, '/Medical/Abbu/xray.jpg');
    await scan();
    const doc = (await documents()).find((d) => d.title === 'Chest X-ray');
    expect(doc).toMatchObject({ missing: true, status: 'ready' });
    await get(`/documents/${doc.id}/file`).expect(410);
  });

  it('shows a failed read, and keeps earlier values when a re-read fails', async () => {
    const bad = kb.addFile('/Medical/Ammi/blurry.jpg', 'blurry', 'image/jpeg').document_id;
    await scan();
    kb.fail(bad, profile, 'unreadable scan');
    await scan();
    expect((await documents()).find((d) => d.originalName === 'blurry.jpg')).toMatchObject({ status: 'failed', error: 'unreadable scan' });

    kb.fail(lipidsKbId, profile, 'model timed out');
    await scan();
    const lipids = (await documents()).find((d) => d.originalName === 'lipids.pdf');
    expect(lipids).toMatchObject({ status: 'ready', title: 'Lipid profile', error: 'model timed out' });
    expect((await get(`/documents/${lipids.id}`).expect(200)).body.findings.observations).toHaveLength(1);
  });

  it('lets people correct values and mark a document checked', async () => {
    const doc = (await documents()).find((d) => d.originalName === 'lipids.pdf');
    const detail = (await get(`/documents/${doc.id}`).expect(200)).body;
    const obs = detail.findings.observations[0];
    await patch(`/findings/observations/${obs.id}`, { value: 6.1 }).expect(200);
    await patch(`/findings/observations/${obs.id}`, { flag: 'sky-high' }).expect(400);
    const after = (await patch(`/documents/${doc.id}`, { verified: true }).expect(200)).body;
    expect(after.verified).toBe(true);
    expect(after.findings.observations[0].value).toBe(6.1);
  });

  it('marks results stale when the AI model changes, and asks kb to backfill on request', async () => {
    kb.finish(hba1cKbId, profile, output({ title: 'HbA1c March' }));
    await scan();
    await patch(`/people/${personId}`, { aiProvider: 'claude' }).expect(200);
    await eventually(async () => {
      expect(kb.profile(profile)!.def.model.provider).toBe('anthropic');
      const doc = (await documents()).find((d) => d.originalName === 'hba1c.pdf');
      expect(doc.stale).toBe(true);
      expect(doc.title).toBe('HbA1c March'); // values stay until re-read
    });
    await post(`/people/${personId}/reextract`).expect(201);
    expect(kb.backfillCalls()).toContainEqual({ profile, pathPrefix: undefined });
  });

  it('serves the reviewed data over MCP to agents with the token', async () => {
    const rpc = (body: object, token = MCP_TOKEN) =>
      http()
        .post('/api/mcp')
        .set('Authorization', `Bearer ${token}`)
        .set('Accept', 'application/json, text/event-stream')
        .send({ jsonrpc: '2.0', id: 1, ...body });
    await rpc({ method: 'tools/list' }, 'wrong-token-wrong-token-wrong').expect(401);
    const list = await rpc({ method: 'tools/list' }).expect(200);
    expect(list.body.result.tools.map((t: { name: string }) => t.name)).toContain('get_lab_history');
    const people = await rpc({ method: 'tools/call', params: { name: 'list_people', arguments: {} } }).expect(200);
    expect(JSON.parse(people.body.result.content[0].text)).toEqual([expect.objectContaining({ id: personId, name: 'Ammi Khan' })]);
  });

  it('never writes anything to storage: only reads, profiles and backfills reach kb', async () => {
    const writes = kb.requests.filter((r) => r.method !== 'GET');
    for (const w of writes) {
      expect(`${w.method} ${w.path}`).toMatch(/^(PUT \/v1\/profiles\/[^/]+|POST \/v1\/profiles\/[^/]+\/backfill)$/);
    }
    expect(kb.requests.every((r) => r.path.startsWith('/v1/'))).toBe(true);
  });
});
