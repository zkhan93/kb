import { Inject, Injectable } from '@nestjs/common';
import { CONFIG } from '../config.js';
import type { AppConfig } from '../config.js';

// Client for kb's /v1 API (contract: knowledge/docs/core-design.md §5).
// kb owns the connection to storage; MedVault only ever reads through it.

export interface KbSource {
  source_id: string;
  name: string;
  kind: string;
  grants: string[];
}

export interface KbDocument {
  document_id: string;
  source_id: string;
  path: string;
  name: string;
  status: 'active' | 'deleted';
  content_hash: string; // "sha256:<hex>"
  mime_type: string | null;
  size: number;
  version_id: string;
  version: number;
  modified_at: string | null;
  deleted_at: string | null;
}

export type KbChangeType =
  | 'created'
  | 'changed'
  | 'renamed'
  | 'moved'
  | 'deleted'
  | 'restored'
  | 'result.ready'
  | 'result.failed';

export interface KbChange {
  seq: number;
  type: KbChangeType;
  document_id: string;
  source_id: string;
  path: string;
  previous_path: string | null;
  version_id: string | null; // null on renamed/moved: the bytes didn't change
  content_hash: string | null;
  occurred_at: string;
  // result.ready / result.failed only
  profile?: string;
  profile_version?: string;
  run_id?: string;
}

/** An extraction profile: what kb should pull out of documents in `scope`, and with which model. */
export interface KbProfileDefinition {
  schema: unknown; // JSON Schema
  prompt: { system: string; user: string };
  model: { provider: 'anthropic' | 'ollama' | 'mock'; name?: string; effort?: string };
  inputs?: string[];
  scope: { source_id: string; path_prefix: string }[]; // [] runs nothing; outside the version hash
}

export interface KbProfileCounts {
  current: number;
  stale: number;
  pending: number;
  failed: number;
}

export interface KbRun {
  run_id: string;
  profile_version: string;
  content_hash: string;
  status: 'done' | 'failed' | 'running';
  provider: string;
  model_requested: string | null;
  model_used: string | null;
  // shared: copied from another profile's run of the same bytes under an identical definition; nothing spent
  trigger: 'new_file' | 'backfill' | 'shared';
  attempt: number;
  tokens: { in: number; out: number } | null;
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
  output: unknown;
}

export type KbResultStatus = 'current' | 'stale' | 'pending' | 'failed' | 'none' | 'out_of_scope';

export interface KbFolderListing {
  source_id: string;
  path: string | null;
  parent: string | null; // null when the parent is outside the grants
  document_count: number;
  folders: { name: string; path: string; document_count: number }[];
}

export class KbError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

/** "sha256:<hex>" -> "<hex>" */
export function sha256Of(contentHash: string): string {
  return contentHash.startsWith('sha256:') ? contentHash.slice(7) : contentHash;
}

/** A person's folder, written "<source_id>:<path>". */
export interface Scope {
  sourceId: string;
  path: string;
}

export function parseScope(s: string): Scope {
  const i = s.indexOf(':');
  if (i <= 0) throw new Error(`"${s}" is not a folder reference (expected "<source>:/path")`);
  const path = ('/' + s.slice(i + 1)).replace(/\/+/g, '/').replace(/(.)\/$/, '$1');
  return { sourceId: s.slice(0, i), path };
}

export const formatScope = (s: Scope) => `${s.sourceId}:${s.path}`;

/** True when `path` is `folder` itself or inside it. Case-sensitive, as kb grants are. */
export function isUnder(path: string, folder: string): boolean {
  const f = folder.replace(/\/+$/, '');
  return f === '' || path === f || path.startsWith(f + '/');
}

@Injectable()
export class KbClient {
  private readonly base: string;
  private readonly token: string;

  constructor(@Inject(CONFIG) config: AppConfig) {
    this.base = config.KB_URL.replace(/\/+$/, '');
    this.token = config.KB_TOKEN;
  }

  private async request(path: string, init: { method?: string; body?: unknown } = {}): Promise<Response> {
    let res: Response;
    const headers: Record<string, string> = { Authorization: `Bearer ${this.token}` };
    if (init.body !== undefined) headers['Content-Type'] = 'application/json';
    try {
      res = await fetch(this.base + path, {
        method: init.method ?? 'GET',
        headers,
        body: init.body === undefined ? undefined : JSON.stringify(init.body),
      });
    } catch (err) {
      throw new KbError(`kb is unreachable at ${this.base}: ${err instanceof Error ? err.message : err}`, 503);
    }
    if (!res.ok) {
      const body = await res.text().catch(() => '');
      throw new KbError(`kb ${path} returned ${res.status}${body ? `: ${body.slice(0, 200)}` : ''}`, res.status);
    }
    return res;
  }

  private async json<T>(path: string, init?: { method?: string; body?: unknown }): Promise<T> {
    return (await this.request(path, init)).json() as Promise<T>;
  }

  /** Register or update a profile. Idempotent: the same definition changes nothing. */
  async putProfile(name: string, def: KbProfileDefinition) {
    return this.json<{ name: string; version: string; changed: boolean; counts: KbProfileCounts }>(
      `/v1/profiles/${encodeURIComponent(name)}`,
      { method: 'PUT', body: def },
    );
  }

  /** Null if MedVault never registered this profile. */
  async profile(name: string) {
    try {
      return await this.json<{ name: string; version: string | null; scope: KbProfileDefinition['scope']; counts: KbProfileCounts }>(
        `/v1/profiles/${encodeURIComponent(name)}`,
      );
    } catch (err) {
      if (err instanceof KbError && err.status === 404) return null;
      throw err;
    }
  }

  /** Re-runs stale and failed documents (never current ones), optionally under one path. */
  async backfill(name: string, pathPrefix?: string) {
    return this.json<{ queued: number }>(`/v1/profiles/${encodeURIComponent(name)}/backfill`, {
      method: 'POST',
      body: pathPrefix ? { path_prefix: pathPrefix } : {},
    });
  }

  /** Null when the document is out of MedVault's grants or unknown. */
  async result(documentId: string, profile: string) {
    try {
      return await this.json<{ status: KbResultStatus; run: KbRun | null }>(
        `/v1/documents/${encodeURIComponent(documentId)}/results/${encodeURIComponent(profile)}`,
      );
    } catch (err) {
      if (err instanceof KbError && err.status === 404) return null;
      throw err;
    }
  }

  async sources(): Promise<KbSource[]> {
    return (await this.json<{ sources: KbSource[] }>('/v1/sources')).sources;
  }

  async documentsPage(opts: { sourceId: string; pathPrefix: string; cursor?: string | null; limit?: number }) {
    const q = new URLSearchParams({ source_id: opts.sourceId, path_prefix: opts.pathPrefix, limit: String(opts.limit ?? 200) });
    if (opts.cursor) q.set('cursor', opts.cursor);
    return this.json<{ documents: KbDocument[]; next_cursor: string | null }>(`/v1/documents?${q}`);
  }

  /** Every active document under a folder, following pagination. */
  async allDocuments(sourceId: string, pathPrefix: string, max = 50_000): Promise<KbDocument[]> {
    const out: KbDocument[] = [];
    let cursor: string | null = null;
    do {
      const page = await this.documentsPage({ sourceId, pathPrefix, cursor, limit: 500 });
      out.push(...page.documents);
      cursor = page.next_cursor;
    } while (cursor && out.length < max);
    return out;
  }

  /** Null when the document is outside MedVault's grants or unknown (kb answers 404). */
  async document(id: string): Promise<KbDocument | null> {
    try {
      return await this.json<KbDocument>(`/v1/documents/${encodeURIComponent(id)}`);
    } catch (err) {
      if (err instanceof KbError && err.status === 404) return null;
      throw err;
    }
  }

  /** Sub-folders of a folder in one source; without `path`, the grant roots. */
  async folders(sourceId: string, path?: string) {
    const q = new URLSearchParams({ source_id: sourceId });
    if (path) q.set('path', path);
    return this.json<KbFolderListing>(`/v1/folders?${q}`);
  }

  async changes(after: number, limit = 500) {
    return this.json<{ changes: KbChange[]; next: number; has_more: boolean }>(`/v1/changes?after=${after}&limit=${limit}`);
  }

  /** The original bytes. Throws KbError 410 if deleted, 502 if storage is unreachable. */
  async content(id: string): Promise<Response> {
    return this.request(`/v1/documents/${encodeURIComponent(id)}/content`);
  }
}
