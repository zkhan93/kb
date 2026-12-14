/**
 * The only place in this app that knows an HTTP API exists.
 *
 * Everything is a relative /api URL: in development Vite proxies them to the
 * Python process, in production the Python process serves this bundle from the
 * same origin. Nothing here is generated from the backend, so the two halves
 * can be deployed and versioned separately — the coupling is the JSON shapes
 * below, and nothing more.
 */

export type Capabilities = {
  stable_object_id?: boolean;
  change_feed?: boolean;
  hash_without_download?: boolean;
  permissions?: boolean;
  addressable_by_id?: boolean;
  propagating_collection_marker?: boolean;
  tier?: number;
};

export type Credential = { key: string; ref: string; present: boolean };

export type Source = {
  id: string;
  kind: string;
  name: string;
  capabilities: Capabilities;
  tier: number | null;
  config: Record<string, unknown>;
  credentials: Credential[];
  inline_secrets: string[];
  cursor: Record<string, unknown>;
  has_cursor: boolean;
  created_at: string | null;
  last_synced_at: string | null;
  documents_active: number;
  documents_tombstoned: number;
};

export type Overview = {
  sources: number;
  documents_active: number;
  documents_tombstoned: number;
  versions: number;
  content_objects: number;
  content_bytes: number;
  artifacts: number;
  events: number;
  folders_tracked: number;
  content_reuse: number;
};

export type DocumentRow = {
  document_id: string;
  source_id: string;
  source_object_id: string | null;
  status: string;
  path: string;
  name: string;
  versions: number;
  locations: number;
  artifacts: number;
  size: number | null;
  content_hash: string | null;
  first_seen_at: string | null;
  last_seen_at: string | null;
  deleted_at: string | null;
};

export type DocumentEvent = {
  event_type: string;
  path: string | null;
  previous_path: string | null;
  content_hash?: string | null;
  detail: Record<string, unknown> | null;
  occurred_at: string | null;
};

export type DocumentDetail = {
  document_id: string;
  source_id: string;
  source_object_id: string | null;
  status: string;
  path: string | null;
  first_seen_at: string | null;
  last_seen_at: string | null;
  deleted_at: string | null;
  locations: {
    path: string;
    name: string;
    parent_path: string;
    is_current: boolean;
    valid_from: string | null;
    valid_to: string | null;
  }[];
  versions: {
    version_id: string;
    sequence: number;
    content_hash: string;
    source_etag: string | null;
    size: number | null;
    is_current: boolean;
    created_at: string | null;
    modified_at: string | null;
  }[];
  artifacts: {
    /** Unique per artifact. Processor + type is not: a summary exists per extractor used. */
    id: string;
    /** Made by the processors as configured now. The rest are kept from earlier settings. */
    current?: boolean;
    artifact_type: string;
    processor: string;
    processor_version: string;
    config_hash: string | null;
    content_hash: string;
    status: string;
    data: unknown;
    created_at: string | null;
  }[];
  events: DocumentEvent[];
};

export type Processor = {
  name: string;
  version: string;
  artifact_type: string;
  requires: string[];
  registered: boolean;
  covered: number;
  total: number;
};

export type Kind = { kind: string; fields: Record<string, string> };

export type CheckResult = {
  ok: boolean;
  summary: string;
  detail?: Record<string, unknown> | null;
  capabilities: Capabilities | null;
};

export type SourceBody = {
  kind: string;
  name?: string;
  config: Record<string, unknown>;
  secrets: Record<string, string>;
};

export type SyncReport = {
  source: string;
  counts: Record<string, number>;
  events: string[];
  truncated: boolean;
  hashed: number;
  hashes_reused: number;
  backfilled: number;
  resumed: boolean;
  processing_failed?: Record<string, string>;
  processed: Record<string, { computed: string[]; reused: string[] }>;
};

export type DoclingOptions = {
  do_ocr: boolean;
  force_ocr: boolean;
  ocr_engine: string;
  table_mode: string;
  pdf_backend: string;
};

export type DoclingSettings = {
  enabled: boolean;
  url: string;
  timeout_seconds: number;
  options: DoclingOptions;
  server_version: string | null;
};

export type ExtractionSettings = {
  docling: DoclingSettings;
  /** Which extractor runs right now: docling-serve, or the local text decoder. */
  active: 'docling' | 'decode';
  choices: { table_mode: string[]; ocr_engine: string[] };
};

export type DoclingCheck = {
  ok: boolean;
  url: string;
  message: string;
  docling_version?: string;
};

/**
 * A bearer token is optional and only needed when the API was started with
 * one. It is held in sessionStorage rather than localStorage so closing the
 * tab forgets it — this UI shows summaries and extracted text of the indexed
 * corpus, which is as sensitive as the corpus itself.
 */
const TOKEN_KEY = 'kb.token';
export const token = {
  get: () => sessionStorage.getItem(TOKEN_KEY),
  set: (v: string | null) =>
    v ? sessionStorage.setItem(TOKEN_KEY, v) : sessionStorage.removeItem(TOKEN_KEY),
};

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = {};
  const bearer = token.get();
  if (bearer) headers.authorization = `Bearer ${bearer}`;
  if (body !== undefined) headers['content-type'] = 'application/json';

  const res = await fetch(`/api${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });

  const text = await res.text();
  let data: unknown = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { detail: text };
  }

  if (!res.ok) {
    // FastAPI says `detail`; our 404 handler says `error`. Accept either, and
    // fall back to the raw body so a proxy error is still legible.
    const d = data as { detail?: unknown; error?: unknown } | null;
    const raw = d?.detail ?? d?.error ?? text;
    throw new ApiError(
      typeof raw === 'string' && raw ? raw : JSON.stringify(raw ?? res.statusText).slice(0, 400),
      res.status,
    );
  }
  return data as T;
}

export const api = {
  overview: () => request<Overview>('GET', '/overview'),
  sources: () => request<{ sources: Source[] }>('GET', '/sources'),
  source: (id: string) => request<Source>('GET', `/sources/${encodeURIComponent(id)}`),
  kinds: () => request<{ kinds: Kind[] }>('GET', '/kinds'),
  processors: () =>
    request<{ processors: Processor[]; content_objects: number }>('GET', '/processors'),

  documents: (params: { source?: string; status?: string; q?: string }) => {
    const p = new URLSearchParams();
    if (params.source) p.set('source', params.source);
    if (params.status) p.set('status', params.status);
    if (params.q) p.set('q', params.q);
    const query = p.toString();
    return request<{ total: number; matched: number; documents: DocumentRow[] }>(
      'GET',
      `/documents${query ? `?${query}` : ''}`,
    );
  },
  document: (id: string) =>
    request<DocumentDetail>('GET', `/documents/${encodeURIComponent(id)}`),

  // -- the write path: source configuration, and nothing else ---------------
  checkUnsaved: (body: SourceBody) => request<CheckResult>('POST', '/sources/check', body),
  checkSaved: (id: string) =>
    request<CheckResult>('POST', `/sources/${encodeURIComponent(id)}/check`),
  createSource: (body: SourceBody & { id: string }) => request<Source>('POST', '/sources', body),
  updateSource: (id: string, body: SourceBody) =>
    request<Source>('PATCH', `/sources/${encodeURIComponent(id)}`, body),
  deleteSource: (id: string, purge: boolean) =>
    request<{ deleted: string; tombstoned_documents: number; removed_secrets: number }>(
      'DELETE',
      `/sources/${encodeURIComponent(id)}${purge ? '?purge=true' : ''}`,
    ),
  sync: (id: string) => request<SyncReport>('POST', `/sources/${encodeURIComponent(id)}/sync`),

  // -- operator settings: configuration kept in kb, edited here -------------
  extractionSettings: () => request<ExtractionSettings>('GET', '/settings/extraction'),
  saveDocling: (body: Partial<DoclingSettings>) =>
    request<ExtractionSettings>('PUT', '/settings/extraction/docling', body),
  checkDocling: (url?: string) =>
    request<DoclingCheck>('POST', '/settings/extraction/docling/check', url ? { url } : {}),
};
