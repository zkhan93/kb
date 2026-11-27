import { createHash, randomUUID } from 'node:crypto';
import http from 'node:http';
import type { AddressInfo } from 'node:net';
import type { KbChange, KbDocument, KbProfileDefinition, KbResultStatus, KbRun } from '../src/kb/kb.client.js';

/**
 * An in-memory kb speaking the parts of the /v1 contract MedVault uses
 * (knowledge/docs/core-design.md §5). Tests drive storage events through it
 * (addFile, move, remove, finish, fail) and read back what MedVault asked for.
 */
export class FakeKb {
  readonly token = 'kbapp_test_' + randomUUID().replace(/-/g, '');
  readonly sourceId = 'nc';
  readonly grants = ['/Medical'];
  readonly requests: { method: string; path: string }[] = [];

  private server!: http.Server;
  private docs = new Map<string, KbDocument & { bytes: Buffer }>();
  private changes: KbChange[] = [];
  private profiles = new Map<string, { def: KbProfileDefinition; version: string }>();
  private results = new Map<string, { status: KbResultStatus; run: KbRun | null }>();
  private backfills: { profile: string; pathPrefix?: string }[] = [];

  url = '';

  async start() {
    this.server = http.createServer((req, res) => void this.handle(req, res));
    await new Promise<void>((r) => this.server.listen(0, '127.0.0.1', r));
    this.url = `http://127.0.0.1:${(this.server.address() as AddressInfo).port}`;
  }

  async stop() {
    await new Promise<void>((r) => this.server.close(() => r()));
  }

  // ---- storage events ----

  addFile(path: string, bytes: Buffer | string, mime = 'application/pdf'): KbDocument {
    const buf = Buffer.from(bytes);
    const doc = {
      document_id: 'doc_' + randomUUID().slice(0, 8),
      source_id: this.sourceId,
      path,
      name: path.split('/').pop()!,
      status: 'active' as const,
      content_hash: 'sha256:' + createHash('sha256').update(buf).digest('hex'),
      mime_type: mime,
      size: buf.length,
      version_id: 'ver_' + randomUUID().slice(0, 8),
      version: 1,
      modified_at: new Date().toISOString(),
      deleted_at: null,
      bytes: buf,
    };
    this.docs.set(doc.document_id, doc);
    this.emit({ type: 'created', document_id: doc.document_id, path, previous_path: null, version_id: doc.version_id, content_hash: doc.content_hash });
    const { bytes: _, ...meta } = doc;
    return meta;
  }

  move(documentId: string, to: string) {
    const doc = this.docs.get(documentId)!;
    const from = doc.path;
    doc.path = to;
    doc.name = to.split('/').pop()!;
    this.emit({ type: 'moved', document_id: documentId, path: to, previous_path: from, version_id: null, content_hash: null });
  }

  remove(documentId: string) {
    const doc = this.docs.get(documentId)!;
    doc.status = 'deleted';
    doc.deleted_at = new Date().toISOString();
    this.emit({ type: 'deleted', document_id: documentId, path: doc.path, previous_path: null, version_id: doc.version_id, content_hash: doc.content_hash });
  }

  /** kb finished a run of `profile` over the document's current bytes. */
  finish(documentId: string, profile: string, output: unknown) {
    this.setRun(documentId, profile, 'done', output, null);
    this.emit({ type: 'result.ready', document_id: documentId, path: this.docs.get(documentId)!.path, previous_path: null, version_id: null, content_hash: this.docs.get(documentId)!.content_hash, profile, profile_version: this.profiles.get(profile)!.version, run_id: this.results.get(`${documentId}|${profile}`)!.run!.run_id });
  }

  fail(documentId: string, profile: string, error: string) {
    this.setRun(documentId, profile, 'failed', null, error);
    this.emit({ type: 'result.failed', document_id: documentId, path: this.docs.get(documentId)!.path, previous_path: null, version_id: null, content_hash: this.docs.get(documentId)!.content_hash, profile, profile_version: this.profiles.get(profile)!.version, run_id: this.results.get(`${documentId}|${profile}`)!.run!.run_id });
  }

  // ---- what MedVault asked for ----

  profile(name: string) {
    return this.profiles.get(name);
  }

  backfillCalls() {
    return [...this.backfills];
  }

  // ---- internals ----

  private setRun(documentId: string, profile: string, status: 'done' | 'failed', output: unknown, error: string | null) {
    const doc = this.docs.get(documentId)!;
    const p = this.profiles.get(profile);
    if (!p) throw new Error(`MedVault never registered profile ${profile}`);
    this.results.set(`${documentId}|${profile}`, {
      status: status === 'done' ? 'current' : 'failed',
      run: {
        run_id: 'run_' + randomUUID().slice(0, 8),
        profile_version: p.version,
        content_hash: doc.content_hash,
        status,
        provider: p.def.model.provider,
        model_requested: p.def.model.name ?? null,
        model_used: p.def.model.name ?? 'mock-1',
        trigger: 'new_file',
        attempt: 1,
        tokens: null,
        error,
        started_at: new Date().toISOString(),
        finished_at: new Date().toISOString(),
        output,
      },
    });
  }

  private emit(c: Omit<KbChange, 'seq' | 'source_id' | 'occurred_at'>) {
    this.changes.push({ seq: this.changes.length + 1, source_id: this.sourceId, occurred_at: new Date().toISOString(), ...c } as KbChange);
  }

  private granted(path: string) {
    return this.grants.some((g) => path === g || path.startsWith(g + '/'));
  }

  private meta(d: KbDocument & { bytes: Buffer }): KbDocument {
    const { bytes: _, ...m } = d;
    return m;
  }

  private async handle(req: http.IncomingMessage, res: http.ServerResponse) {
    const url = new URL(req.url!, 'http://kb');
    this.requests.push({ method: req.method!, path: url.pathname });
    const send = (status: number, body?: unknown) => {
      res.writeHead(status, { 'Content-Type': 'application/json' }).end(body === undefined ? '' : JSON.stringify(body));
    };
    if (req.headers.authorization !== `Bearer ${this.token}`) return send(401, { error: 'unauthorized' });
    const chunks: Buffer[] = [];
    for await (const c of req) chunks.push(c as Buffer);
    const body = chunks.length ? JSON.parse(Buffer.concat(chunks).toString()) : undefined;
    const parts = url.pathname.split('/').filter(Boolean).map(decodeURIComponent);
    const q = url.searchParams;

    if (parts[0] !== 'v1') return send(404);
    const [, resource, id, sub, subId] = parts;

    if (resource === 'sources' && req.method === 'GET') {
      return send(200, { sources: [{ source_id: this.sourceId, name: 'Nextcloud', kind: 'webdav', grants: this.grants }] });
    }
    if (resource === 'changes' && req.method === 'GET') {
      const after = Number(q.get('after') ?? 0);
      const limit = Number(q.get('limit') ?? 500);
      const page = this.changes.filter((c) => c.seq > after && this.granted(c.path)).slice(0, limit);
      const next = page.length ? page[page.length - 1].seq : Math.max(after, this.changes.length);
      return send(200, { changes: page, next, has_more: this.changes.some((c) => c.seq > next && this.granted(c.path)) });
    }
    if (resource === 'folders' && req.method === 'GET') {
      const base = q.get('path') ?? this.grants[0];
      if (!this.granted(base)) return send(404);
      const below = [...this.docs.values()].filter((d) => d.status === 'active' && d.path.startsWith(base + '/'));
      const names = new Set(below.map((d) => d.path.slice(base.length + 1).split('/')).filter((p) => p.length > 1).map((p) => p[0]));
      return send(200, {
        source_id: this.sourceId,
        path: q.get('path'),
        parent: null,
        document_count: below.length,
        folders: [...names].map((n) => ({ name: n, path: `${base}/${n}`, document_count: below.filter((d) => d.path.startsWith(`${base}/${n}/`)).length })),
      });
    }
    if (resource === 'documents' && !id && req.method === 'GET') {
      const prefix = q.get('path_prefix') ?? '/';
      const docs = [...this.docs.values()].filter(
        (d) => d.status === 'active' && d.source_id === q.get('source_id') && this.granted(d.path) && (d.path === prefix || d.path.startsWith(prefix.replace(/\/$/, '') + '/')),
      );
      return send(200, { documents: docs.map((d) => this.meta(d)), next_cursor: null });
    }
    if (resource === 'documents' && id) {
      const doc = this.docs.get(id);
      if (!doc || !this.granted(doc.path)) return send(404);
      if (!sub) return send(200, this.meta(doc));
      if (sub === 'content') {
        if (doc.status === 'deleted') return send(410);
        res.writeHead(200, { 'Content-Type': doc.mime_type ?? 'application/octet-stream' }).end(doc.bytes);
        return;
      }
      if (sub === 'results' && subId) {
        return send(200, this.results.get(`${id}|${subId}`) ?? { status: this.profiles.has(subId) ? 'pending' : 'none', run: null });
      }
    }
    if (resource === 'profiles' && id) {
      if (req.method === 'PUT' && !sub) {
        const { scope: _, ...versioned } = body as KbProfileDefinition;
        const version = createHash('sha256').update(JSON.stringify(versioned)).digest('hex');
        const prev = this.profiles.get(id);
        this.profiles.set(id, { def: body, version });
        if (prev && prev.version !== version) {
          for (const [k, r] of this.results) if (k.endsWith(`|${id}`) && r.status === 'current') r.status = 'stale';
        }
        return send(200, { name: id, version, changed: prev?.version !== version, counts: this.counts(id) });
      }
      if (req.method === 'GET' && !sub) {
        const p = this.profiles.get(id);
        return p ? send(200, { name: id, version: p.version, scope: p.def.scope, counts: this.counts(id) }) : send(404);
      }
      if (req.method === 'POST' && sub === 'backfill') {
        this.backfills.push({ profile: id, pathPrefix: body?.path_prefix });
        return send(200, { queued: 1 });
      }
    }
    return send(404);
  }

  private counts(profile: string) {
    const c = { current: 0, stale: 0, pending: 0, failed: 0 };
    for (const [k, r] of this.results) if (k.endsWith(`|${profile}`) && r.status in c) c[r.status as keyof typeof c]++;
    return c;
  }
}
