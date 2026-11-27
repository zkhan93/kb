import {
  BadRequestException,
  Body,
  Controller,
  Delete,
  Get,
  GoneException,
  Inject,
  Param,
  ParseIntPipe,
  Patch,
  Post,
  Query,
  Res,
} from '@nestjs/common';
import type { Response } from 'express';
import { eq } from 'drizzle-orm';
import path from 'node:path/posix';
import { Readable } from 'node:stream';
import { z } from 'zod';
import { DB } from '../db/db.module.js';
import type { Db } from '../db/db.module.js';
import * as s from '../db/schema.js';
import { ExtractionService } from '../kb/extraction.service.js';
import { formatScope, isUnder, KbClient, KbError, parseScope } from '../kb/kb.client.js';
import { KbSync } from '../kb/kb.sync.js';
import { FINDING_TABLES, FindingKind, RecordsService } from './records.service.js';

const date = z.string().regex(/^\d{4}-\d{2}-\d{2}$/).nullable().optional();
const personBody = z.object({
  name: z.string().trim().min(1),
  paths: z.array(z.string().trim().min(1)).optional(),
  birthDate: date,
  sex: z.string().nullable().optional(),
  relation: z.string().nullable().optional(),
  aiProvider: z.enum(['claude', 'ollama', 'mock']).nullable().optional(),
  notes: z.string().nullable().optional(),
});

const documentPatch = z.object({
  docDate: date,
  docType: z.string().optional(),
  title: z.string().optional(),
  provider: z.string().nullable().optional(),
  summary: z.string().optional(),
  verified: z.boolean().optional(),
});

// Fields a person may correct on each kind of finding.
const findingPatch: Record<FindingKind, z.ZodObject> = {
  observations: z.object({
    name: z.string(),
    canonicalName: z.string(),
    value: z.number().nullable(),
    valueText: z.string().nullable(),
    unit: z.string().nullable(),
    refLow: z.number().nullable(),
    refHigh: z.number().nullable(),
    refText: z.string().nullable(),
    flag: z.enum(['high', 'low', 'normal', 'abnormal']).nullable(),
    effectiveDate: date,
  }).partial(),
  medications: z.object({
    name: z.string(),
    dose: z.string().nullable(),
    frequency: z.string().nullable(),
    route: z.string().nullable(),
    instructions: z.string().nullable(),
    startDate: date,
    endDate: date,
    status: z.enum(['active', 'stopped', 'unknown']),
  }).partial(),
  conditions: z.object({ name: z.string(), icd10: z.string().nullable(), onsetDate: date, status: z.enum(['active', 'resolved', 'unknown']) }).partial(),
  allergies: z.object({ substance: z.string(), reaction: z.string().nullable(), severity: z.string().nullable() }).partial(),
  immunizations: z.object({ vaccine: z.string(), date, doseNumber: z.string().nullable() }).partial(),
};

function parse<T extends z.ZodType>(schema: T, body: unknown): z.infer<T> {
  const r = schema.safeParse(body);
  if (!r.success) throw new BadRequestException(r.error.issues.map((i) => `${i.path.join('.')}: ${i.message}`).join('; '));
  return r.data;
}

function kindOf(kind: string): FindingKind {
  if (!(kind in FINDING_TABLES)) throw new BadRequestException(`Unknown finding kind "${kind}"`);
  return kind as FindingKind;
}

@Controller()
export class RecordsController {
  constructor(
    @Inject(DB) private readonly db: Db,
    private readonly records: RecordsService,
    private readonly extraction: ExtractionService,
    private readonly sync: KbSync,
    private readonly kb: KbClient,
  ) {}

  /** A person's folders must lie inside what kb lets MedVault read. */
  private async checkPaths(paths: string[] | undefined): Promise<string[] | undefined> {
    if (!paths) return undefined;
    const sources = await this.kb.sources();
    const out: string[] = [];
    for (const raw of paths) {
      let scope;
      try {
        scope = parseScope(raw);
      } catch (err) {
        throw new BadRequestException((err as Error).message);
      }
      const src = sources.find((x) => x.source_id === scope.sourceId);
      if (!src) throw new BadRequestException(`kb has no source "${scope.sourceId}" that MedVault may read`);
      if (!src.grants.some((g) => isUnder(scope.path, g))) {
        throw new BadRequestException(`"${scope.path}" is outside what kb lets MedVault read (${src.grants.join(', ')})`);
      }
      out.push(formatScope(scope));
    }
    return [...new Set(out)];
  }

  /** The kb document currently holding a MedVault document's original. */
  private async kbDocumentFor(documentId: number): Promise<string> {
    const f = await this.db.query.files.findFirst({
      where: eq(s.files.documentId, documentId),
      orderBy: (f, { desc }) => [desc(f.seenAt)],
    });
    if (!f) throw new GoneException('The original is no longer in the watched folders');
    return f.kbDocumentId;
  }

  // ---- folders, as kb sees them (read-only) ----

  /**
   * Sub-folders of a folder, for the "watch a folder" picker, from kb's /v1/folders.
   * The top level lists the folders kb lets MedVault read, across all sources.
   * `documentCount` counts documents anywhere below a folder.
   */
  @Get('storage/folders')
  async folders(@Query('path') p = '') {
    if (!p) {
      const sources = await this.kb.sources();
      const roots = await Promise.all(sources.map(async (src) => ({ src, listing: await this.kb.folders(src.source_id) })));
      return {
        path: '',
        parent: null,
        documentCount: roots.reduce((n, r) => n + r.listing.document_count, 0),
        folders: roots.flatMap(({ src, listing }) =>
          listing.folders.map((f) => ({
            name: sources.length > 1 ? `${src.name}: ${f.path}` : f.path,
            path: formatScope({ sourceId: src.source_id, path: f.path }),
            documentCount: f.document_count,
          })),
        ),
      };
    }
    let scope;
    try {
      scope = parseScope(p);
    } catch (err) {
      throw new BadRequestException((err as Error).message);
    }
    let listing;
    try {
      listing = await this.kb.folders(scope.sourceId, scope.path);
    } catch (err) {
      if (err instanceof KbError && err.status === 404) throw new BadRequestException('Outside what MedVault may read');
      throw err;
    }
    return {
      path: formatScope(scope),
      parent: listing.parent ? formatScope({ sourceId: scope.sourceId, path: listing.parent }) : '',
      documentCount: listing.document_count,
      folders: listing.folders.map((f) => ({
        name: f.name,
        path: formatScope({ sourceId: scope.sourceId, path: f.path }),
        documentCount: f.document_count,
      })),
    };
  }

  // ---- people ----

  @Get('people')
  people() {
    return this.db.query.people.findMany({ orderBy: (p, { asc }) => [asc(p.name)] });
  }

  @Post('people')
  async createPerson(@Body() body: unknown) {
    const data = parse(personBody, body);
    const paths = (await this.checkPaths(data.paths)) ?? [];
    const [person] = await this.db.insert(s.people).values({ ...data, paths }).returning();
    void this.sync.personChanged(person.id).catch(() => {});
    return person;
  }

  @Get('people/:id')
  person(@Param('id', ParseIntPipe) id: number) {
    return this.records.person(id);
  }

  @Patch('people/:id')
  async updatePerson(@Param('id', ParseIntPipe) id: number, @Body() body: unknown) {
    const data = parse(personBody.partial(), body);
    await this.records.person(id);
    const paths = await this.checkPaths(data.paths);
    const [p] = await this.db
      .update(s.people)
      .set({ ...data, ...(paths ? { paths } : {}) })
      .where(eq(s.people.id, id))
      .returning();
    if (paths || data.aiProvider !== undefined) void this.sync.personChanged(id).catch(() => {});
    return p;
  }

  @Get('people/:id/summary')
  summary(@Param('id', ParseIntPipe) id: number) {
    return this.records.summary(id);
  }

  @Get('people/:id/documents')
  documents(@Param('id', ParseIntPipe) id: number) {
    return this.records.documents(id);
  }

  @Get('people/:id/labs')
  labs(@Param('id', ParseIntPipe) id: number) {
    return this.records.labSeries(id);
  }

  /** "Check now": read new changes from kb. kb itself decides when to rescan storage. */
  @Post('scan')
  async scan() {
    return { changes: await this.sync.poll() };
  }

  // ---- documents ----

  @Get('documents/:id')
  document(@Param('id', ParseIntPipe) id: number) {
    return this.records.documentWithFindings(id);
  }

  @Patch('documents/:id')
  async updateDocument(@Param('id', ParseIntPipe) id: number, @Body() body: unknown) {
    const data = parse(documentPatch, body);
    await this.records.document(id);
    await this.db.update(s.documents).set(data).where(eq(s.documents.id, id));
    return this.records.documentWithFindings(id);
  }

  /** Streams the original file from storage. */
  @Get('documents/:id/file')
  async file(@Param('id', ParseIntPipe) id: number, @Res() res: Response) {
    const doc = await this.records.document(id);
    let upstream: globalThis.Response;
    try {
      upstream = await this.kb.content(await this.kbDocumentFor(id));
    } catch (err) {
      if (err instanceof KbError && err.status === 410) throw new GoneException('The original was deleted');
      throw err;
    }
    res.setHeader('Content-Type', doc.mimeType);
    res.setHeader('Content-Disposition', `inline; filename*=UTF-8''${encodeURIComponent(path.basename(doc.path))}`);
    res.setHeader('Cache-Control', 'private, no-store');
    Readable.fromWeb(upstream.body as any).pipe(res);
  }

  /** Asks kb to read this document again. kb re-runs only stale or failed results. */
  @Post('documents/:id/reprocess')
  async reprocess(@Param('id', ParseIntPipe) id: number) {
    const doc = await this.records.document(id);
    const f = await this.db.query.files.findFirst({
      where: eq(s.files.documentId, id),
      orderBy: (f, { desc }) => [desc(f.seenAt)],
    });
    if (!f) throw new GoneException('The original is no longer in the watched folders');
    return this.extraction.reextract(doc.personId, f.path);
  }

  // ---- extraction (done by kb) ----

  /** The person's kb profile: how many of their documents are current, stale, pending or failed. */
  @Get('people/:id/extraction')
  async extractionStatus(@Param('id', ParseIntPipe) id: number) {
    await this.records.person(id);
    return (await this.extraction.status(id)) ?? { profile: null, version: null, counts: { current: 0, stale: 0, pending: 0, failed: 0 } };
  }

  /** Re-reads every stale or failed document of a person, e.g. after switching AI model. */
  @Post('people/:id/reextract')
  async reextract(@Param('id', ParseIntPipe) id: number) {
    await this.records.person(id);
    return this.extraction.reextract(id);
  }

  // ---- findings (values the AI extracted) ----

  @Patch('findings/:kind/:id')
  async updateFinding(@Param('kind') kind: string, @Param('id', ParseIntPipe) id: number, @Body() body: unknown) {
    const k = kindOf(kind);
    const table = FINDING_TABLES[k];
    const [row] = await this.db.update(table).set(parse(findingPatch[k], body)).where(eq(table.id, id)).returning();
    return row;
  }

  @Delete('findings/:kind/:id')
  async deleteFinding(@Param('kind') kind: string, @Param('id', ParseIntPipe) id: number) {
    const table = FINDING_TABLES[kindOf(kind)];
    await this.db.delete(table).where(eq(table.id, id));
    return { deleted: true };
  }
}
